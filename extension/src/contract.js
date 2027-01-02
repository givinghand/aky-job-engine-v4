// The paths of the AKY V4 Assistant API, shared by the extension and its tests.
// No personal candidate data or secrets are stored here.

export const CONTRACT_VERSION = "v4-assistant-1";

export const ENDPOINTS = {
  jobs: () => "/v4/assistant/jobs",
  intake: () => "/v4/assistant/intake",
  match: () => "/v4/assistant/match",
  job: (id) => `/v4/assistant/jobs/${encodeURIComponent(id)}`,
  prepare: (id) => `/v4/assistant/jobs/${encodeURIComponent(id)}/prepare`,
  documents: (id) => `/v4/assistant/jobs/${encodeURIComponent(id)}/documents`,
  answers: (id) => `/v4/assistant/jobs/${encodeURIComponent(id)}/answers`,
  contacts: (id) => `/v4/assistant/jobs/${encodeURIComponent(id)}/contacts`,
  drafts: (id) => `/v4/assistant/jobs/${encodeURIComponent(id)}/drafts`,
  applicationResult: (id) => `/v4/assistant/jobs/${encodeURIComponent(id)}/application-result`,
};

export const RESULT_STATUSES = [
  "USER_CONFIRMED",
  "RECEIPT_CONFIRMED",
  "SUBMITTED_UNVERIFIED",
  "SKIPPED",
];
