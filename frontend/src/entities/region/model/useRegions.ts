import { useEffect, useMemo, useState } from 'react';
import { getRegionBoundaries, listRegions } from '../api/regionApi';
import type { Region, RegionList, RegionSummary } from './types';

function mergeRegions(regions: RegionList, added: RegionList): RegionList {
  const byId = new Map(regions.map((region) => [region.region_id, region]));
  for (const region of added) {
    byId.set(region.region_id, region);
  }
  return [...byId.values()];
}

export function useRegions() {
  const [regions, setRegions] = useState<RegionList | null>(null);
  const [error, setError] = useState<Error | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    listRegions(controller.signal)
      .then((next) => {
        if (!controller.signal.aborted) {
          setRegions((current) => mergeRegions(next, current ?? []));
        }
      })
      .catch((err: Error) => !controller.signal.aborted && setError(err));
    return () => controller.abort();
  }, [attempt]);

  function retry() {
    setError(null);
    setAttempt((current) => current + 1);
  }

  function addRegion(region: RegionSummary) {
    setRegions((current) => mergeRegions(current ?? [], [region]));
  }

  return { regions, error, addRegion, retry };
}

type BoundaryResponse = { boundaries: Region[]; error?: never } | { error: Error };

export function useRegionBoundaries(regionIds: readonly string[]) {
  const [attempt, setAttempt] = useState(0);
  const key = JSON.stringify(regionIds);
  const request = useMemo(() => ({ key, attempt }), [key, attempt]);
  const [settled, setSettled] = useState<{
    request: typeof request;
    response: BoundaryResponse;
  } | null>(null);

  useEffect(() => {
    const ids = JSON.parse(request.key) as string[];
    if (!ids.length) return;

    const controller = new AbortController();
    getRegionBoundaries(ids, controller.signal)
      .then((boundaries) => {
        if (!controller.signal.aborted) setSettled({ request, response: { boundaries } });
      })
      .catch((error: Error) => {
        if (!controller.signal.aborted) setSettled({ request, response: { error } });
      });
    return () => controller.abort();
  }, [request]);

  function retry() {
    setAttempt((current) => current + 1);
  }

  const response = settled?.request === request ? settled.response : undefined;
  return {
    boundaries: response && 'boundaries' in response ? response.boundaries : undefined,
    error: response?.error,
    isLoading: regionIds.length > 0 && !response,
    retry,
  };
}
