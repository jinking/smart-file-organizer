// Shared API types for the fixed workbench. Keep in sync with backend/api/service.py.

export interface Meta {
  provider: { provider: string; model: string; base_url: string; api_key_configured: boolean };
  data_scope: {
    remote_llm: string[];
    remote_ocr: string[];
    policy_version: string;
    embedding_enabled: boolean;
  };
  limits: {
    input_token_budget: number;
    max_batch: number;
    ocr_page_budget: number;
    max_taxonomy_depth: number;
    max_taxonomy_categories: number;
  };
  naming: {
    fields: string[];
    default_policy: NamingPolicyPayload;
    separators: string[];
  };
  data_dir: string;
  started_at: string;
  session?: { actor: string; channel: string; expires_at: number };
}

export interface Category {
  category_id: string;
  name: string;
  parent_id: string | null;
  definition: string;
  include_rules: string[];
  exclude_rules: string[];
  representative_file_ids: string[];
}

export interface TaxonomyDoc {
  taxonomy_id: string;
  version: number;
  primary_dimension: string;
  rationale: string;
  categories: Category[];
  unresolved_file_ids: string[];
}

export interface TaxonomyRecord {
  taxonomy_id: string;
  task_id: string;
  version: number;
  status: string;
  taxonomy: TaxonomyDoc;
  validation: Record<string, unknown>;
  model?: string;
  prompt_version?: string;
  created_at?: string;
}

export interface TaxonomyPayload {
  latest: TaxonomyRecord | null;
  confirmed: TaxonomyRecord | null;
  confirmed_version: number | null;
  latest_version: number | null;
  latest_is_confirmed: boolean;
  category_counts: Record<string, number>;
  decisions?: DecisionCounts;
}

export interface DecisionCounts {
  total: number;
  by_state: Record<string, number>;
  proposed: number;
  needs_review: number;
  confirmed: number;
  skipped: number;
  unclassified: number;
}

export interface TaskCounts {
  files_total: number;
  by_status: Record<string, number>;
  by_kind: Record<string, number>;
  by_extraction: Record<string, number>;
  profiles: number;
  profiles_needs_review: number;
  llm: Record<string, unknown>;
}

export interface PlanSummary {
  plan_id: string;
  revision: number;
  digest: string;
  validation_status: string;
  target_root: string;
  created_at?: string;
  copy_count: number;
  skip_count: number;
  outcome: string;
  stale: boolean;
}

export interface ExecutionSummary {
  execution_id: string;
  plan_id: string;
  state: string;
  outcome: string | null;
  error: string | null;
  recovery_required: boolean;
  created_at?: string;
  finished_at?: string;
}

export interface Job {
  job_id: string;
  task_id: string | null;
  kind: string;
  target_id: string | null;
  state: string;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  error: { code: string; message: string; details?: unknown } | null;
  result: unknown;
}

export interface TaskDetail {
  task_id: string;
  source_root: string;
  goal: string;
  phase: string;
  state: string;
  revision: number;
  consent_remote: boolean;
  blocked_reason: string | null;
  created_at: string;
  updated_at: string;
  target_root_suggested: string;
  counts: TaskCounts;
  decisions: DecisionCounts;
  taxonomy: TaxonomyPayload;
  review_complete: boolean;
  plan: PlanSummary | null;
  execution: ExecutionSummary | null;
  active_job: Job | null;
  pending_review_count?: number;
  execution_blockers?: string[];
  relations_summary?: { total: number; by_type: Record<string, number> };
  global_validation?: GlobalValidation | null;
}

export interface GlobalValidation {
  version?: string;
  task_id?: string;
  taxonomy_version?: number;
  issues: GlobalValidationIssue[];
  counts: Record<string, number>;
  relations: { total: number; by_type: Record<string, number> };
  checked?: Record<string, number>;
  single_primary_location: boolean;
  created_at?: string;
}

export interface GlobalValidationIssue {
  code: string;
  severity: string;
  message: string;
  category_ids?: string[];
  file_ids?: string[];
  evidence?: EvidenceItem[];
  relation_id?: string;
  relation_type?: string;
}

export interface TaskListItem {
  task_id: string;
  source_root: string;
  goal: string;
  phase: string;
  state: string;
  revision: number;
  created_at: string;
  updated_at: string;
}

export interface ProfileSummary {
  file_format?: string | null;
  document_type?: string | null;
  business_category?: string | null;
  title?: string | null;
  summary?: string | null;
  domain?: string | null;
  business_purpose?: string | null;
  content_parsed?: boolean;
  extraction_status?: string | null;
  basis?: string | null;
  needs_review: boolean;
  review_reasons: string[];
  model?: string | null;
  prompt_version?: string | null;
}

export interface Decision {
  taxonomy_id?: string;
  taxonomy_version?: number;
  category_id: string | null;
  review_state: string;
  needs_review: boolean;
  review_reasons: string[];
  candidates: { category_id?: string; reason?: string }[];
  evidence_refs: string[];
  rationale: string | null;
  source: string | null;
  model: string | null;
  prompt_version: string | null;
  name_override: string | null;
  confirmed_by: string | null;
  user_skipped: boolean;
  user_override: unknown;
  server_fields: Record<string, unknown>;
}

export interface NameQuality {
  score?: number;
  legal?: boolean;
  extension_preserved?: boolean;
  semantic_duplicate_count?: number;
  duplicates?: string[][];
  folder_duplicate?: number;
  folder_duplicates?: string[][];
  key_tokens_preserved?: boolean;
  key_tokens_missing?: string[];
  has_document_type?: boolean;
  readable?: boolean;
  issues?: string[];
  length?: number;
}

export interface NamePreview {
  name: string;
  folder: string;
  target_rel: string | null;
  template: string | null;
  fields_used: string[];
  fallback: boolean;
  override: boolean;
  collision: boolean;
  renamed: boolean;
  conflict: boolean;
  conflict_reason: string | null;
  kept_original?: boolean;
  strategy?: string | null;
  reason_codes?: string[];
  reason_text?: string;
  field_evidence?: Record<string, EvidenceItem[]>;
  evidence_sources?: string[];
  quality?: NameQuality;
  original_quality?: NameQuality;
  dedup_removed?: string[];
  key_tokens?: string[];
  evidence_sufficient?: boolean;
}

export interface FileRow {
  file_id: string;
  relative_path: string;
  original_name: string;
  kind: string;
  file_status: string;
  detected_type: string | null;
  size: number;
  sha256: string | null;
  skip_reason: string | null;
  error: string | null;
  profile: ProfileSummary | null;
  decision: Decision | null;
  name: NamePreview | null;
}

export interface FilesResponse {
  task_id: string;
  items: FileRow[];
  total: number;
  page: number;
  page_size: number;
  counts: DecisionCounts;
}

export interface EvidenceItem {
  field?: string;
  source?: string;
  source_ref?: string;
  quote?: string;
  locator?: string;
}

export interface ProfileRecord {
  file_id: string;
  profile: Record<string, unknown> & {
    file_format?: string | null;
    business_category?: string | null;
    content_parsed?: boolean;
    extraction_status?: string | null;
    title?: string;
    document_type?: string;
    summary?: string;
    domain?: string;
    business_purpose?: string;
    topics?: string[];
    keywords?: string[];
    basis?: string;
    evidence?: EvidenceItem[];
    needs_review?: boolean;
    review_reasons?: string[];
    entities?: Record<string, string[]>;
    dates?: Record<string, string | null>;
    identifiers?: Record<string, string | null>;
  };
  basis?: string;
  needs_review?: boolean;
  review_reasons?: string[];
  model?: string;
  prompt_version?: string;
  created_at?: string;
}

export interface EvidenceSummaryField {
  field: string;
  value: unknown;
  sources: EvidenceItem[];
  sufficient: boolean;
}

export interface EvidenceSummary {
  status: string;
  label: string;
  content_parsed: boolean;
  basis?: string | null;
  fields: EvidenceSummaryField[];
  missing_fields: string[];
}

export interface FileIdentity {
  file_id: string;
  original_name: string;
  relative_path: string;
  display_name: string;
  extraction_metadata_name?: string | null;
  profile_source_file?: Record<string, unknown>;
  evidence_file_ids: string[];
  all_correspond: boolean;
}

export interface FileRelation {
  id: string;
  relation_type: string;
  summary: string;
  file_a: string;
  file_b: string;
  files: { file_id: string; original_name: string | null; relative_path: string | null; category_id?: string | null; category_name?: string | null }[];
  evidence: EvidenceItem[];
  metrics?: Record<string, unknown>;
  created_at?: string;
  other?: { file_id: string; original_name: string | null; relative_path: string | null; category_id?: string | null; category_name?: string | null };
}

export interface FileDetail {
  file: {
    file_id: string;
    relative_path: string;
    original_name: string;
    kind: string;
    status: string;
    detected_type: string | null;
    size: number;
    mtime_ns: number | null;
    sha256: string | null;
    skip_reason: string | null;
    error: string | null;
  };
  file_identity?: FileIdentity | null;
  extraction: {
    method: string | null;
    status: string | null;
    metadata_original_name?: string | null;
    content_parsed?: boolean;
    warnings: string[];
    segments_total: number;
    segments: { segment_id: string; locator: string; source_method: string; text: string; truncated: boolean }[];
    truncated: boolean;
  } | null;
  profile: ProfileRecord | null;
  evidence_summary?: EvidenceSummary | null;
  field_confirmations?: Record<string, unknown>;
  relations?: FileRelation[];
  decision: Decision | null;
  name: NamePreview | null;
  reviews: { action: string; actor: string; timestamp: string; revision: number }[];
}

export interface PlanEntry {
  file_id: string;
  source_rel: string;
  target_rel: string | null;
  expected_sha256: string | null;
  size: number;
  operation: string;
  skip_reason: string | null;
  original_name?: string | null;
  suggested_name?: string | null;
  category_id?: string | null;
  category_name?: string | null;
  review_state?: string | null;
  review_reasons?: string[];
  name_status?: "kept_original" | "renamed" | "manual" | "user_override" | "conflict" | null;
  kept_original?: boolean;
  renamed?: boolean;
  conflict?: boolean;
  category_changed?: boolean;
  previous_category_name?: string | null;
  insufficient_evidence?: boolean;
  evidence_status?: "sufficient" | "insufficient" | "metadata_only" | "missing";
  name_reason?: string;
  previous_state?: string | null;
  previous_error?: string | null;
}

export interface PlanView {
  plan_id: string;
  task_id: string;
  revision: number;
  taxonomy_version: number;
  naming_version: number;
  source_root: string;
  target_root: string;
  digest: string;
  validation_status: string;
  files_total: number;
  copy_count: number;
  skip_count: number;
  skip_by_reason: Record<string, number>;
  bytes_to_copy: number;
  pending_review: number;
  name_conflicts: number;
  no_operation: boolean;
  has_failed_sources: boolean;
  outcome: string;
  conflicts: unknown[];
  stored: boolean;
  created_at: string;
  frozen_plan: { entries: PlanEntry[] } & Record<string, unknown>;
  entries: PlanEntry[];
  target_exists: boolean;
  is_latest_plan: boolean;
  task_revision_now: number | null;
  stale: boolean;
  approval: { id: string; confirmed_at: string; consumed_at: string | null; consumed_by_execution_id: string | null } | null;
  execution_id: string | null;
  blockers: string[];
  can_confirm: boolean;
  filter_counts?: Record<string, number>;
  previous_execution_id?: string;
  unresolved_previous_items?: number;
}

export interface NamingPolicyPayload {
  templates: Record<string, string[]>;
  separator: string;
  fallback_rules: Record<string, string>;
  limits: Record<string, number>;
}

export interface NamingPolicy extends NamingPolicyPayload {
  id?: string;
  task_id?: string;
  version: number;
  created_at?: string;
}

export interface ExecutionItem {
  seq: number;
  file_id: string;
  operation: string;
  source_rel: string;
  target_rel: string | null;
  skip_reason: string | null;
  state: string;
  error: string | null;
  expected_sha256: string | null;
  actual_sha256: string | null;
  size: number;
  bytes_written: number;
  published_at: string | null;
  verified_at: string | null;
}

export interface ExecutionReport {
  execution_id: string;
  task_id: string;
  plan_id: string;
  approval_id: string;
  state: string;
  outcome: string | null;
  error: string | null;
  recovery_required: boolean;
  cancel_requested: boolean;
  started_at: string | null;
  finished_at: string | null;
  duration_s: number | null;
  source_root: string;
  target_root: string;
  plan_digest: string;
  plan_revision: number;
  taxonomy_version: number;
  naming_version: number;
  approval: {
    id: string;
    actor: string;
    channel: string;
    confirmed_at: string;
    consumed_at: string | null;
    consumed_by_execution_id: string | null;
  } | null;
  counts: {
    files_total: number;
    copy_planned: number;
    skip_total: number;
    verified: number;
    failed: number;
    not_run: number;
    recovery_required: number;
    cleaned: number;
    in_flight: number;
    closed: boolean;
    skip_by_reason: Record<string, number>;
  };
  item_states: Record<string, number>;
  bytes_planned: number;
  bytes_written: number;
  source_integrity: { scope: string; computed: boolean; checked: number; all_unchanged: boolean | null; files: unknown[]; note?: string };
  output_integrity: { computed: boolean; checked: number; all_verified: boolean | null; files: unknown[] };
  items: ExecutionItem[];
  job: Job | null;
  running: boolean;
  can_cancel: boolean;
  can_reconcile: boolean;
  can_remaining_plan: boolean;
  can_cleanup: boolean;
}
