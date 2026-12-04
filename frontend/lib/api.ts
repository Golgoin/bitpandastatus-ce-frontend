'use server'

export interface AssetNetwork {
  id: string;
  name: string;
  logo_dark: string | null;
  coin_network_id: string | null;
  is_deposit_allowed: boolean;
  is_withdraw_allowed: boolean;
  is_operational: boolean;
  is_default: boolean;
  free_deposit_min_threshold: string | null;
  minimum_deposit_amount: string | null;
  wallet_deposit_fee: string | null;
  minimum_withdrawal_amount: string | null;
  wallet_withdrawal_fee: string | null;
  max_withdrawal_amount: string | null;
  max_withdrawal_amount_24h: string | null;
}

export interface AssetSetting {
  pid: string;
  name: string;
  symbol: string;
  asset_type_name: string;
  asset_group_name: string;
  withdraw_active: boolean | null;
  deposit_active: boolean | null;
  buy_active: boolean | null;
  sell_active: boolean | null;
  limit_order: boolean | null;
  stakeable: number;
  fusion: boolean | null;
  maintenance: boolean | null;
  margin: number;
  networks: AssetNetwork[];
  isNew?: boolean;
}

export type UpdateStatusValue = string | number | boolean | null;

export interface UpdateStatusLine {
  key: string;
  value: UpdateStatusValue;
  omitKey?: boolean;
}

export type UpdateStatus = string | UpdateStatusLine[];

export interface UpdateLog {
  component_name: string;
  changed_at: string;
  new_status: UpdateStatus;
  old_status?: string | null;
  update_id?: number;
  description?: string;
}

interface RawUpdateLog {
  id?: number;
  update_id?: number;
  component_name: string;
  changed_at: string;
  new_status: unknown;
  old_status?: unknown;
  description?: unknown;
}

interface RawSetting {
  pid: string;
  name: string;
  symbol: string;
  asset_type: string;
  asset_group: string;
  withdraw_active?: boolean | null;
  deposit_active?: boolean | null;
  buy_active?: boolean | null;
  sell_active?: boolean | null;
  limit_order_enabled?: boolean | null;
  staking_interest?: number | string | null;
  is_fusion_enabled?: boolean | null;
  is_maintenance?: boolean | null;
  max_leverage?: number | null;
  networks?: RawAssetNetwork[];
}

interface RawNewAsset {
  pid: string;
}

interface RawNewAssetsResponse {
  data?: RawNewAsset[];
}

interface RawAssetNetwork {
  id: string;
  name: string;
  logo_dark?: string | null;
  coin_network_id?: string | null;
  is_deposit_allowed?: boolean | null;
  is_withdraw_allowed?: boolean | null;
  is_operational?: boolean | null;
  is_default?: boolean | null;
  free_deposit_min_threshold?: string | number | null;
  minimum_deposit_amount?: string | number | null;
  wallet_deposit_fee?: string | number | null;
  minimum_withdrawal_amount?: string | number | null;
  wallet_withdrawal_fee?: string | number | null;
  max_withdrawal_amount?: string | number | null;
  max_withdrawal_amount_24h?: string | number | null;
}

const isRecord = (value: unknown): value is Record<string, unknown> => (
  typeof value === 'object' && value !== null && !Array.isArray(value)
);

const isRawAssetNetwork = (value: unknown): value is RawAssetNetwork => {
  if (!isRecord(value)) return false;
  return typeof value.id === 'string' && typeof value.name === 'string';
};

const normalizeValue = (value: unknown): UpdateStatusValue | null => {
  if (typeof value === 'boolean') return value;

  if (value === null || value === undefined) return null;

  if (typeof value === 'string') {
    const trimmed = value.trim();
    return trimmed ? trimmed : null;
  }
  if (typeof value === 'number') return value;

  if (Array.isArray(value)) {
    const joined = value.map(item => String(item).trim()).filter(Boolean).join(', ');
    return joined ? joined : null;
  }

  if (isRecord(value)) {
    return JSON.stringify(value);
  }

  return String(value);
};

const formatStatusLine = (key: string, value: unknown, omitKey = false): UpdateStatusLine | null => {
  const normalized = normalizeValue(value);
  if (normalized === null || normalized === '') return null;

  return { key, value: normalized, omitKey };
};

const normalizeNewStatus = (rawStatus: unknown): UpdateStatus => {
  if (typeof rawStatus === 'string') {
    return rawStatus.trim();
  }
  if (!isRecord(rawStatus)) {
    const normalized = normalizeValue(rawStatus);
    if (normalized === null || normalized === '') return '';
    return [{ key: 'status', value: normalized, omitKey: true }];
  }

  const entries = Object.entries(rawStatus);
  if (!entries.length) return '';

  const orderedKeys = [
    'status',
    'buy_active',
    'sell_active',
    'withdraw_active',
    'deposit_active',
    'stakeable',
    'fusion',
    'limit_order',
    'maintenance',
    'margin'
  ];

  const lines: UpdateStatusLine[] = [];
  const used = new Set<string>();

  orderedKeys.forEach(key => {
    if (Object.prototype.hasOwnProperty.call(rawStatus, key)) {
      const omitKey = key === 'status';
      const line = formatStatusLine(key, rawStatus[key], omitKey);
      if (line) lines.push(line);
      used.add(key);
    }
  });

  entries
    .filter(([key]) => !used.has(key))
    .sort(([keyA], [keyB]) => keyA.localeCompare(keyB))
    .forEach(([key, value]) => {
      const line = formatStatusLine(key, value);
      if (line) lines.push(line);
    });

  return lines.length > 0 ? lines : '';
};

const normalizeDescription = (description: unknown): string => {
  if (!description) return '';
  if (typeof description === 'string') return description;
  if (!isRecord(description)) return String(description);

  const blocks: string[][] = [];
  const pushBlock = (block: string[]) => {
    if (block.length > 0) {
      blocks.push(block);
    }
  };

  const bodyLines: string[] = [];
  if (typeof description.body === 'string') {
    const trimmed = description.body.trim();
    if (trimmed) bodyLines.push(trimmed);
  }
  pushBlock(bodyLines);

  const scheduleLines: string[] = [];
  if (typeof description.scheduled_for === 'string') {
    const trimmed = description.scheduled_for.trim();
    if (trimmed) scheduleLines.push(`Scheduled for: ${trimmed}`);
  }
  if (typeof description.scheduled_until === 'string') {
    const trimmed = description.scheduled_until.trim();
    if (trimmed) scheduleLines.push(`Scheduled until: ${trimmed}`);
  }
  pushBlock(scheduleLines);

  const affectedComponentsLines: string[] = [];
  if (Array.isArray(description.affected_components) && description.affected_components.length > 0) {
    const components = description.affected_components.map(component => String(component).trim()).filter(Boolean);
    if (components.length > 0) {
      affectedComponentsLines.push('Affected components:');
      components.forEach(component => affectedComponentsLines.push(component));
    }
  }
  pushBlock(affectedComponentsLines);

  const affectedAssetsLines: string[] = [];
  if (Array.isArray(description.affected_assets) && description.affected_assets.length > 0) {
    const assets = description.affected_assets.map(asset => String(asset).trim()).filter(Boolean);
    assets.forEach(asset => affectedAssetsLines.push(asset));
  }
  pushBlock(affectedAssetsLines);

  const linkLines: string[] = [];
  if (typeof description.shortlink === 'string') {
    const link = description.shortlink.trim();
    if (link) linkLines.push(`Link: <a href="${link}">${link}</a>`);
  }
  pushBlock(linkLines);

  const lines: string[] = [];
  blocks.forEach((block, index) => {
    if (index > 0) {
      lines.push('');
    }
    lines.push(...block);
  });

  return lines.join('<BR>');
};

const normalizeUpdates = (rawUpdates: RawUpdateLog[]): UpdateLog[] => (
  rawUpdates.map(update => {
    const updateId = typeof update.id === 'number'
      ? update.id
      : typeof update.update_id === 'number'
        ? update.update_id
        : undefined;

    const oldStatus = typeof update.old_status === 'string'
      ? update.old_status
      : update.old_status == null
        ? null
        : String(update.old_status);

    return {
      update_id: updateId,
      component_name: update.component_name,
      changed_at: update.changed_at,
      new_status: normalizeNewStatus(update.new_status),
      old_status: oldStatus,
      description: normalizeDescription(update.description)
    };
  })
);

const normalizeOptionalString = (value: unknown): string | null => {
  if (value === null || value === undefined) return null;
  if (typeof value === 'string') {
    const trimmed = value.trim();
    return trimmed ? trimmed : null;
  }
  if (typeof value === 'number') return String(value);
  return null;
};

const normalizeAssetNetworks = (rawNetworks: unknown): AssetNetwork[] => {
  if (!Array.isArray(rawNetworks)) return [];

  return rawNetworks
    .filter(isRawAssetNetwork)
    .map(network => ({
      id: network.id,
      name: network.name,
      logo_dark: normalizeOptionalString(network.logo_dark),
      coin_network_id: normalizeOptionalString(network.coin_network_id),
      // /settings omits false booleans for these network flags.
      is_deposit_allowed: network.is_deposit_allowed ?? false,
      is_withdraw_allowed: network.is_withdraw_allowed ?? false,
      is_operational: network.is_operational ?? false,
      is_default: network.is_default === true,
      free_deposit_min_threshold: normalizeOptionalString(network.free_deposit_min_threshold),
      minimum_deposit_amount: normalizeOptionalString(network.minimum_deposit_amount),
      wallet_deposit_fee: normalizeOptionalString(network.wallet_deposit_fee),
      minimum_withdrawal_amount: normalizeOptionalString(network.minimum_withdrawal_amount),
      wallet_withdrawal_fee: normalizeOptionalString(network.wallet_withdrawal_fee),
      max_withdrawal_amount: normalizeOptionalString(network.max_withdrawal_amount),
      max_withdrawal_amount_24h: normalizeOptionalString(network.max_withdrawal_amount_24h)
    }));
};

const CACHE_TTL_MS = 60_000;
const FAILURE_RETRY_DELAY_MS = 10_000;
const MAX_SNAPSHOT_AGE_MS = 15 * 60_000;
const CORE_REQUEST_TIMEOUT_MS = 5_000;
const NEW_ASSETS_TIMEOUT_MS = 2_000;

type AssetData = { settings: AssetSetting[]; updates: UpdateLog[] };

// One normalized snapshot and one shared refresh per server process.
let snapshot: { data: AssetData; loadedAt: number } | null = null;
let refreshInFlight: Promise<void> | null = null;
let retryAfter = 0;

async function fetchJson<T>(url: string | URL, feed: string, timeoutMs: number): Promise<T> {
  try {
    const response = await fetch(url, { cache: 'no-store', signal: AbortSignal.timeout(timeoutMs) });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return await response.json() as T;
  } catch (error) {
    throw new Error(`Failed to load ${feed}`, { cause: error });
  }
}

async function fetchNewAssetIds(): Promise<Set<string>> {
  const url = process.env.BITPANDA_NEW_ASSETS_URL ?? 'https://api.bitpanda.com/v1/prices/assets/new';
  try {
    const result = await fetchJson<RawNewAssetsResponse>(url, 'new assets', NEW_ASSETS_TIMEOUT_MS);
    if (!Array.isArray(result?.data)) throw new Error('Expected a new-assets list');
    return new Set(result.data.map(asset => asset.pid));
  } catch (error) {
    console.warn('New asset badges unavailable:', error);
    return new Set();
  }
}

async function fetchAssetData(): Promise<AssetData> {
  // Defaults to the public Bitpanda Status Community API.
  const baseUrl = process.env.STATUS_API_BASE_URL ?? 'https://bitpandastatus.info';
  const settingsUrl = process.env.STATUS_API_SETTINGS_URL ?? `${baseUrl}/api/settings`;
  const updatesUrl = new URL(process.env.STATUS_API_UPDATES_URL ?? `${baseUrl}/api/updates`);
  const limit = Number.parseInt(process.env.STATUS_API_UPDATES_LIMIT ?? '', 10);
  updatesUrl.searchParams.set('limit', String(Number.isFinite(limit) && limit > 0 ? limit : 1000));

  const [rawSettings, rawUpdates, newPids] = await Promise.all([
    fetchJson<RawSetting[]>(settingsUrl, 'settings', CORE_REQUEST_TIMEOUT_MS),
    fetchJson<RawUpdateLog[]>(updatesUrl, 'updates', CORE_REQUEST_TIMEOUT_MS),
    fetchNewAssetIds(),
  ]);

  const settings: AssetSetting[] = rawSettings.map(setting => {
    const stakingInterest = typeof setting.staking_interest === 'number' || typeof setting.staking_interest === 'string'
      ? Number(setting.staking_interest)
      : 0;

    return {
      pid: setting.pid,
      name: setting.name,
      symbol: setting.symbol,
      asset_type_name: setting.asset_type,
      asset_group_name: setting.asset_group,
      withdraw_active: setting.withdraw_active ?? false,
      deposit_active: setting.deposit_active ?? false,
      buy_active: setting.buy_active ?? false,
      sell_active: setting.sell_active ?? false,
      limit_order: setting.limit_order_enabled ?? false,
      stakeable: Number.isFinite(stakingInterest) ? stakingInterest : 0,
      fusion: setting.is_fusion_enabled ?? false,
      maintenance: setting.is_maintenance ?? false,
      margin: setting.max_leverage ?? 0,
      networks: normalizeAssetNetworks(setting.networks),
      isNew: newPids.has(setting.pid),
    };
  });

  return { settings, updates: normalizeUpdates(rawUpdates) };
}

async function refreshAssetData() {
  try {
    const data = await fetchAssetData();
    snapshot = { data, loadedAt: Date.now() };
    retryAfter = 0;
  } catch (error) {
    retryAfter = Date.now() + FAILURE_RETRY_DELAY_MS;
    console.error('Error fetching asset data:', error);
  }
}

export async function getAssetData() {
  const now = Date.now();
  if ((!snapshot || now - snapshot.loadedAt >= CACHE_TTL_MS) && now >= retryAfter) {
    refreshInFlight ??= refreshAssetData().finally(() => { refreshInFlight = null; });
    await refreshInFlight;
  }

  if (!snapshot) return null;
  const age = Date.now() - snapshot.loadedAt;
  if (age >= MAX_SNAPSHOT_AGE_MS) return null;
  return { ...snapshot.data, isStale: age >= CACHE_TTL_MS };
}
