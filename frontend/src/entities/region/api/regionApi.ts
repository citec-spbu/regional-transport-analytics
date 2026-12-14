import { request } from '@/shared/api';
import type { Region, RegionList } from '../model/types';

export function listRegions(signal?: AbortSignal): Promise<RegionList> {
  return request('/regions', { signal });
}

export function getRegionBoundaries(regionIds: string[], signal?: AbortSignal): Promise<Region[]> {
  const path = regionIds.map(encodeURIComponent).join(',');
  return request(`/regions/${path}`, { signal });
}

function regionForm(file: File) {
  const body = new FormData();
  body.append('file', file);
  return body;
}

export function uploadRegion(file: File): Promise<Region> {
  return request('/regions', { method: 'POST', body: regionForm(file) });
}

export function updateRegion(regionId: string, file: File): Promise<Region> {
  return request(`/regions/${encodeURIComponent(regionId)}`, {
    method: 'PUT',
    body: regionForm(file),
  });
}
