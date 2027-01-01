// Shared AKY V4 Assistant API contract (Agent A <-> Claude backend) and deterministic mock fixtures.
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

// Synthetic fixture data used strictly in offline/mock mode and automated tests.
export const MOCK_FIXTURES = {
  jobs: [
    {
      job_id: 101,
      application_id: 501,
      title: "Project Controls Manager",
      company: "Acme EPC Engineering",
      location: "Istanbul, Türkiye",
      url: "https://careers.acme-epc.example/jobs/req-101",
      apply_url: "https://careers.acme-epc.example/jobs/req-101/apply",
      platform: "company_site",
      score: 92,
      status: "SHORTLISTED",
      cv_ready: true,
      cv_revision: 3,
      salary_target: "5,850 EUR / monthly (gross)",
      company_research: {
        sector: "EPC / Infrastructure",
        summary: "International EPC contractor delivering industrial and data center facilities.",
        email_policy: "ALLOWED",
      },
    },
  ],
  documents: {
    101: {
      job_id: 101,
      cv_revision: 3,
      ready: true,
      stale: false,
      cv_pdf: {
        filename: "AKY_V18_CV_Project_Controls_Manager_v3.pdf",
        url: "data:application/pdf;base64,JVBERi0xLjQKJSBtb2NrIGN2Cg==",
        sha256: "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
      },
      cover_letter_pdf: {
        filename: "AKY_V18_Cover_Letter_Project_Controls_Manager_v3.pdf",
        url: "data:application/pdf;base64,JVBERi0xLjQKJSBtb2NrIGNsCg==",
        sha256: "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
      },
    },
  },
  answers: {
    101: {
      job_id: 101,
      country: "TR",
      profile: {
        first_name: "Demo",
        last_name: "Candidate",
        email: "demo.candidate@example.invalid",
        phone: "+00 000 000 00 00",
        city: "Istanbul",
        country: "Türkiye",
        linkedin: "https://linkedin.com/in/demo-candidate",
        website: "",
        university: "Example Technical University",
        department: "Civil Engineering",
        graduation_year: "2016",
        languages: "English (Fluent), Turkish (Native)",
        certifications: "PMP, Primavera P6",
      },
      answers: [
        { key: "relocation", label: "Taşınma / Relocation", value: "Yes — open to domestic and international relocation." },
        { key: "notice_period", label: "İhbar süresi / Notice period", value: "0 days (Immediately available)" },
        { key: "start_date", label: "İşe başlama / Start date", value: "Immediately available" },
        { key: "salary_expectation", label: "Maaş beklentisi / Salary expectation", value: "Negotiable depending on responsibilities, location and total compensation package." },
        { key: "work_authorization_outside_turkiye", label: "Çalışma izni / Work authorization", value: "Willing to relocate and complete applicable work authorization requirements before employment." },
        { key: "visa_sponsorship_needed", label: "Vize sponsorluğu / Sponsorship", value: "Requires country-specific work permit verification." },
      ],
    },
  },
  contacts: {
    101: [
      {
        name: "Talent Acquisition Desk",
        role: "Recruiting",
        email: "careers@acme-epc.example",
        verification_status: "VERIFIED",
        source_url: "https://careers.acme-epc.example/contact",
      },
    ],
  },
  drafts: {
    101: [
      {
        id: "draft-101",
        to: "careers@acme-epc.example",
        subject: "Application — Project Controls Manager (Ref: REQ-101)",
        body: "Dear Hiring Team,\n\nI have submitted my application for the Project Controls Manager role. My tailored CV and cover letter are attached.\n\nKind regards",
        status: "DRAFT",
      },
    ],
  },
};
