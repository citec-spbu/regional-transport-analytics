export function readRegionIds(params: URLSearchParams): string[] {
  const value = params.get('region_ids') ?? params.get('region_id');
  return value ? [...new Set(value.toLowerCase().split(','))] : [];
}

export function regionSearchParams(regionIds: readonly string[]): URLSearchParams {
  return new URLSearchParams(regionIds.length ? { region_ids: regionIds.join(',') } : {});
}
