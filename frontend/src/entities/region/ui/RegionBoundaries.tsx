import { useEffect, useMemo } from 'react';
import { geoJSON, latLngBounds } from 'leaflet';
import { GeoJSON, useMap } from 'react-leaflet';
import type { Region } from '../model/types';

export function RegionBoundaries({ regions }: { regions: readonly Region[] }) {
  const map = useMap();
  const bounds = useMemo(() => {
    const combined = latLngBounds([]);
    for (const region of regions) {
      combined.extend(geoJSON(region.boundary).getBounds());
    }
    return combined;
  }, [regions]);

  useEffect(() => {
    if (bounds.isValid()) map.fitBounds(bounds, { padding: [40, 40] });
  }, [map, bounds]);

  return regions.map((region) => (
    <GeoJSON
      key={region.region_id}
      data={region.boundary}
      interactive={false}
      style={{ color: '#0f62fe', weight: 2, fillOpacity: 0.05 }}
    />
  ));
}
