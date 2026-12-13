import { request } from '@/shared/api';
import type { Region, RegionList } from '../model/types';

export function listRegions(signal?: AbortSignal): Promise<RegionList> {
  return request('/regions', { signal });
}

export function getRegionBoundaries(regionIds: string[], signal?: AbortSignal): Promise<Region[]> {
  const path = regionIds.map(encodeURIComponent).join(',');
  return request(`/regions/${path}`, { signal });
}

export function uploadRegion(file: File): Promise<Region> {
  const body = new FormData();
  body.append('file', file);
  return request('/regions', { method: 'POST', body });
}
