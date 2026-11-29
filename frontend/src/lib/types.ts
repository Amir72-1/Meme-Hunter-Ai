export type TokenSummary = {
  token_address: string;
  name: string | null;
  symbol: string | null;
  chain: string;
  dex_name: string | null;
  pair_address: string | null;
  last_discovered_at: string | null;
  filter_status: string | null;
  latest_snapshot: {
    price_usd: number | null;
    liquidity_usd: number | null;
    volume_24h: number | null;
    recorded_at: string;
    pair_address: string | null;
  } | null;
  safety_status: string;
};

export type TokenIntelligence = {
  token_address: string;
  name: string | null;
  symbol: string | null;
  tracked_pool: string | null;
  dex_name: string | null;
  last_discovered_at: string | null;
  latest_snapshot_at: string | null;
  price_usd: number | null;
  liquidity_usd: number | null;
  market_cap: number | null;
  snapshot_freshness: string;
  snapshot_age_seconds: number | null;
  security_status: string | null;
  security_score: number | null;
  security_band: string | null;
  security_confidence: number | null;
  security_completeness: number | null;
  security_stale: boolean;
  security_unknown_categories: string[];
  opportunity_status: string | null;
  opportunity_score: number | null;
  opportunity_classification: string | null;
  opportunity_confidence: number | null;
  opportunity_stale: boolean;
  opportunity_stale_reason: string | null;
  identity_configured: boolean;
  identity_status: string;
  identity_matches_tracked_pool: boolean | null;
  identity_live_guarantee: boolean;
  missing: string[];
};

export type TokenIntelligenceList = {
  items: TokenIntelligence[];
  total: number;
  limit: number;
  offset: number;
  sort: string;
  order: string;
};

export type TokenListResponse = {
  items: TokenSummary[];
  total: number;
  limit: number;
  offset: number;
};

export type PaperPosition = {
  id: number;
  mint_address: string;
  quantity: string;
  average_cost_usd: string;
  cost_basis_usd: string;
  realized_pnl_usd: string;
  mark_price_usd: string | null;
  market_value_usd: string | null;
  unrealized_pnl_usd: string | null;
  valuation_status: string;
  updated_at: string | null;
  entry_pair_address: string | null;
  tracked_pair_address: string | null;
  entry_pair_warning: string | null;
};

export type PaperPortfolio = {
  starting_cash_usd: string;
  cash_available_usd: string;
  cash_reserved_usd: string;
  realized_pnl_usd: string;
  unrealized_pnl_usd: string | null;
  positions_market_value_usd: string | null;
  equity_usd: string | null;
  valuation_status: string;
  unknown_positions: string[];
  positions: PaperPosition[];
  mode: string;
  initialized?: boolean;
  book_status?: string;
  note: string;
};

export type PaperStatus = {
  mode: string;
  auto_trading: boolean;
  live_trading: boolean;
  wallet_connected: boolean;
  automatic_orders: boolean;
  starting_cash_usd: string;
  cash_available_usd: string;
  equity_usd: string | null;
  valuation_status: string;
  note: string;
};

export type PaperOrder = {
  id: number;
  client_order_id: string;
  mint_address: string;
  side: string;
  status: string;
  observed_price_usd: string | null;
  simulated_price_usd: string | null;
  fill_quantity: string | null;
  fill_notional_usd: string | null;
  reject_reason: string | null;
  assumptions?: Record<string, unknown> | null;
  fee_bps?: string | null;
  slippage_bps?: string | null;
  fee_usd?: string | null;
  slippage_usd?: string | null;
  created_at: string | null;
  filled_at: string | null;
};

export type PaperOrderInspect = {
  id: number;
  client_order_id: string;
  mint_address: string;
  side: string;
  status: string;
  recorded_entry_price: string | null;
  simulated_price_usd: string | null;
  source_quote: string | null;
  pool_address: string | null;
  tracked_pool: string | null;
  slippage_bps: string | null;
  fee_bps: string | null;
  fee_usd: string | null;
  slippage_usd: string | null;
  quantity: string | null;
  cost_basis: string | null;
  paper_quote_id: number | null;
  entry_pair_warning: string | null;
  assumptions: Record<string, unknown> | null;
  notes: string[];
  created_at: string | null;
  filled_at: string | null;
  rewritten: boolean;
};

export type TokenResearch = {
  summary: TokenIntelligence;
  snapshots: MarketSnapshot[];
  snapshot_limit: number;
  snapshot_truncated: boolean;
  snapshot_count: number;
  security: {
    latest: {
      scanned_at?: string;
      status?: string;
      stored_status?: string;
      risk_band?: string | null;
      risk_score?: number | null;
      confidence?: number | null;
      completeness?: number | null;
      unknown_categories?: string[];
      warnings?: string[];
      explanation?: string;
    } | null;
    history: { scanned_at?: string; status?: string; stored_status?: string }[];
  };
  opportunity: {
    latest: {
      assessed_at?: string;
      status?: string;
      ranking_label?: string | null;
      opportunity_score?: number | null;
      explanation?: string;
      confidence?: number | null;
    } | null;
    history: { assessed_at?: string; status?: string; ranking_label?: string }[];
  };
  identity: PairIdentityInspect;
  evidence: CombinedEvidenceInspect;
  quote: PaperQuote | null;
  paper_orders: PaperOrderInspect[];
  warnings: string[];
  missing: string[];
  executable: boolean;
  wrote_database: boolean;
  external_request: boolean;
  scan: boolean;
  note: string;
};

export type OpportunityAssessment = {
  status: string;
  ranking_label: string;
  opportunity_score: number | null;
  confidence: number;
  data_completeness: number;
  missing_components: string[];
  warnings: string[];
  explanation: string;
  narrative_match_count: number | null;
  security_coverage: string | null;
  assessed_at: string;
};

export type TokenOpportunity = {
  token_address: string;
  symbol: string | null;
  name: string | null;
  liquidity_usd: number | null;
  assessment: OpportunityAssessment | null;
  freshness: { is_stale: boolean; stale_reason: string | null } | null;
  safety_note: string;
};

export type RiskAssessment = {
  status: string;
  observed_risk: number | null;
  risk_score: number | null;
  risk_band: string | null;
  confidence: number;
  completeness: number;
  unknown_categories: string[];
  explanation: string;
  warnings: string[];
  scanned_at: string;
};

export type TokenSecurity = {
  token_address: string;
  symbol: string | null;
  name: string | null;
  assessment: RiskAssessment | null;
  lock_status: string | null;
  control_findings: { code: string; severity: string; status: string; explanation: string }[];
  safety_note: string;
};

export type PairIdentityInspect = {
  mint_address: string;
  configured: boolean;
  status: string;
  tracked_pool_address: string | null;
  identity_gate_accepts: boolean;
  identity_gate_reason: string | null;
  executable: boolean;
  live_guarantee: boolean;
  latest: {
    pool_address: string;
    program_id: string | null;
    verified_base_mint: string | null;
    verified_quote_mint: string | null;
    stored_status: string;
    reject_reason: string | null;
    matches_tracked_pool: boolean;
    superseded: boolean;
    context_slot: number | null;
    verified_at: string | null;
    live_guarantee: boolean;
  } | null;
  history?: {
    stored_status: string;
    reject_reason: string | null;
    verified_at: string | null;
    live_guarantee: boolean;
  }[];
  note: string;
};

export type CombinedEvidenceRecord = {
  id: number;
  mint_address: string;
  pool_address: string;
  evidence_source: string;
  stored_status: string;
  reject_reason: string | null;
  currently_fresh: boolean;
  executable: boolean;
  price_source: string;
  price_usd: string | null;
  price_observed_at: string | null;
  ingested_at: string | null;
  tx_signature: string | null;
  reserve_snapshot_slot: number | null;
  price_current_status: string;
  reserve_current_status: string;
  notes: string | null;
};

export type CombinedEvidenceInspect = {
  mint_address: string;
  latest: CombinedEvidenceRecord | null;
  history: CombinedEvidenceRecord[];
  count: number;
  executable: boolean;
  live_guarantee?: boolean;
  max_quote_age_seconds: number;
  note: string;
};

export type MarketSnapshot = {
  id: number;
  price_usd: number | null;
  liquidity_usd: number | null;
  market_cap?: number | null;
  volume_24h: number | null;
  recorded_at: string;
  pair_address: string | null;
  dex_name: string | null;
};

export type TokenHistory = {
  token_address: string;
  items: MarketSnapshot[];
  snapshot_note?: string;
};

export type PaperQuote = {
  pair_address: string | null;
  price_usd: number | null;
  liquidity_usd: number | null;
  source: string | null;
  freshness_basis: string | null;
  status: string;
  reject_reason: string | null;
  executable: boolean;
  quote_age_seconds: number | null;
  market_observed_at: string | null;
  note: string;
};
