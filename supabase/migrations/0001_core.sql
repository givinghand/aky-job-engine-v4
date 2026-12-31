-- Core schema. Kept out of `public` so the Supabase Data API never exposes it.
create schema if not exists aky;
set search_path = aky;

create table companies (
  id bigint generated always as identity primary key,
  legal_name text not null,
  name_key text not null unique,
  canonical_domain text,
  aliases text[] not null default '{}',
  office_locations text[] not null default '{}',
  last_seen timestamptz not null default now()
);

create table sources (
  id text primary key,
  type text not null,
  base_url text not null,
  terms_url text,
  permitted boolean not null default false,
  requires_key boolean not null default false,
  polling_interval_minutes int not null default 240,
  health text not null default 'UNKNOWN' check (health in ('UNKNOWN','OK','DEGRADED','FAILED','DISABLED')),
  last_error_code text,
  last_success timestamptz
);

create table job_postings (
  id bigint generated always as identity primary key,
  company_id bigint not null references companies(id),
  source_id text not null references sources(id),
  external_id text,
  url text not null,
  apply_url text not null,
  canonical_hash text not null,
  title text not null,
  description text,
  description_hash text not null,
  location text not null default '',
  workplace_type text,
  language text,
  published_at timestamptz,
  source_updated_at timestamptz,
  first_seen_at timestamptz not null default now(),
  last_seen timestamptz not null default now(),
  duplicate_of bigint references job_postings(id),
  status text not null default 'NORMALIZED' check (status in
    ('DISCOVERED','NORMALIZED','FILTERED_OUT','SCORED','REVIEW_REQUIRED','SHORTLISTED','DUPLICATE','CLOSED'))
);

create table job_scores (
  id bigint generated always as identity primary key,
  job_id bigint not null references job_postings(id) on delete cascade,
  model_version text not null,
  description_hash text not null,
  total_score int not null check (total_score between 0 and 100),
  dimensions jsonb not null,
  role_family text,
  rejection_reasons text[] not null default '{}',
  flags text[] not null default '{}',
  evaluated_at timestamptz not null default now(),
  unique (job_id, model_version, description_hash)
);

create table candidate_facts (
  fact_id text primary key,
  employer text,
  project text,
  statement text not null,
  amounts text[] not null default '{}',
  source_ref text not null,
  claim_type text not null,
  approved boolean not null default false
);

create table cv_variants (
  id bigint generated always as identity primary key,
  job_id bigint not null references job_postings(id),
  version int not null default 1,
  profile text not null,
  fact_map jsonb not null,
  requirements jsonb not null default '{}',
  storage_keys jsonb not null default '{}',
  content_hash text not null,
  input_hash text not null,
  ats_validation jsonb not null default '{}',
  passed boolean not null default false,
  created_at timestamptz not null default now(),
  unique (job_id, input_hash),
  unique (job_id, version)
);

create table applications (
  id bigint generated always as identity primary key,
  job_id bigint not null references job_postings(id),
  company_id bigint not null references companies(id),
  candidate_id text not null default 'primary',
  submission_intent text not null default 'initial',
  dry_run boolean not null,
  cv_variant_id bigint references cv_variants(id),
  provider text not null,
  submission_mode text not null,
  state text not null default 'TAILORING' check (state in
    ('TAILORING','DOCUMENTS_READY','DOCUMENTS_FAILED','WAITING_USER_ANSWER','SUBMIT_READY','SUBMITTING',
     'SUBMITTED_UNVERIFIED','APPLIED_CONFIRMED','SUBMISSION_FAILED','MANUAL_ONLY','CLOSED')),
  submitted_at timestamptz,
  receipt_id text,
  confirmation_source text check (confirmation_source in ('PORTAL_ID','PORTAL_EMAIL','PROVIDER_API','SIMULATED')),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (job_id, candidate_id, submission_intent, dry_run),
  constraint confirmed_needs_receipt check
    (state <> 'APPLIED_CONFIRMED' or (receipt_id is not null and confirmation_source is not null)),
  constraint simulation_is_labelled check
    ((confirmation_source is distinct from 'SIMULATED') or dry_run),
  constraint dry_run_never_real check
    (not dry_run or confirmation_source is null or confirmation_source = 'SIMULATED')
);

create table contacts (
  id bigint generated always as identity primary key,
  company_id bigint not null references companies(id),
  person_name text,
  role text,
  work_email_encrypted text not null,
  email_hash text not null,
  confidence numeric(4,3) not null default 0,
  verification_status text not null default 'UNVERIFIED' check (verification_status in ('UNVERIFIED','VERIFIED','REJECTED','SYNTHETIC')),
  source text not null,
  source_url text,
  verified_at timestamptz,
  unique (company_id, email_hash)
);

create table outreach (
  id bigint generated always as identity primary key,
  application_id bigint not null references applications(id),
  contact_id bigint not null references contacts(id),
  outreach_kind text not null default 'initial' check (outreach_kind in ('initial','followup')),
  dry_run boolean not null,
  subject text not null,
  body_encrypted text not null,
  template_hash text not null,
  rationale jsonb not null default '{}',
  state text not null default 'OUTREACH_READY' check (state in
    ('OUTREACH_READY','SENDING','OUTREACH_SENT','SEND_UNCERTAIN','RESPONSE_RECEIVED','FOLLOWUP_DUE','CLOSED','BLOCKED')),
  gmail_message_id text,
  thread_id text,
  sent_at timestamptz,
  followup_count int not null default 0,
  created_at timestamptz not null default now(),
  unique (application_id, contact_id, outreach_kind)
);

create table suppressions (
  email_hash text primary key,
  reason text not null,
  created_at timestamptz not null default now()
);

create table inbox_events (
  id bigint generated always as identity primary key,
  gmail_message_id text not null unique,
  thread_id text,
  classification text not null,
  related_outreach_id bigint references outreach(id),
  dry_run boolean not null default false,
  processed_at timestamptz not null default now()
);

create table sync_cursors (
  source_id text primary key,
  last_cursor text,
  last_succeeded_at timestamptz,
  current_window_start timestamptz
);

create table manual_actions (
  id bigint generated always as identity primary key,
  action_key text not null unique,
  job_id bigint references job_postings(id),
  application_id bigint references applications(id),
  reason text not null,
  priority int not null default 2 check (priority between 1 and 4),
  instructions text not null,
  original_url text,
  dry_run boolean not null,
  todoist_task_id text unique,
  created_at timestamptz not null default now(),
  resolved_at timestamptz
);

create table workflow_runs (
  id bigint generated always as identity primary key,
  github_run_id text not null,
  attempt int not null default 1,
  workflow text not null,
  dry_run boolean not null,
  started_at timestamptz not null default now(),
  finished_at timestamptz,
  counts jsonb not null default '{}',
  exit_status text not null default 'RUNNING',
  unique (github_run_id, attempt, workflow)
);

create table llm_usage (
  id bigint generated always as identity primary key,
  model text not null,
  job_id bigint references job_postings(id),
  input_tokens int not null,
  output_tokens int not null,
  cost_usd numeric(10,6) not null,
  created_at timestamptz not null default now()
);

create table approved_scope (
  id bigint generated always as identity primary key,
  kind text not null check (kind in ('application','outreach')),
  role_families text[] not null,
  countries text[] not null,
  companies text[] not null default '{}',
  max_per_day int not null check (max_per_day between 1 and 10),
  approved_by text not null,
  note text not null,
  approved_at timestamptz not null default now(),
  expires_at timestamptz not null,
  revoked_at timestamptz
);

create table automation_state (
  singleton boolean primary key default true check (singleton),
  global_state text not null default 'RUNNING' check (global_state in ('RUNNING','STOPPED')),
  updated_by text not null default 'migration',
  updated_at timestamptz not null default now()
);
insert into automation_state default values;
