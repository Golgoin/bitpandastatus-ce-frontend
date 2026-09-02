import type { AssetSetting, UpdateLog } from './api';
import type { AssetSettingTransport } from './asset-transport';

export type SearchParamsRecord = { [key: string]: string | string[] | undefined };

export type UpdateLogWithPin = UpdateLog & { isPinned?: boolean };

export interface StatusPageData {
  settings: AssetSetting[];
  updates: UpdateLogWithPin[];
}

export interface StatusPageTransport {
  settings: AssetSettingTransport[];
  updates: UpdateLogWithPin[];
}
