// Подписи итоговых метрик из вики и поддерживаемых прежних показателей.
const METRIC_LABELS: Readonly<Record<string, string>> = {
  warehouse_count: 'Количество складов',
  intersection_count: 'Количество перекрёстков',
  road_segment_count: 'Количество дорожных участков',
  nearest_warehouse_distance_m: 'Расстояние до ближайшего склада по дорогам',
  nearby_warehouse_count: 'Количество складов в пределах 2 км по дорогам',
  pagerank: 'PageRank',
  betweenness_centrality: 'Центральность по посредничеству',
  route_fraction: 'Доля складских маршрутов',
  vertex_count: 'Число вершин',
  edge_count: 'Число рёбер',
  avg_degree: 'Средняя степень вершины',
  physical_degree: 'Степень вершины',
  total_rail_length_km: 'Общая длина железнодорожных путей',
  station_count: 'Количество станций',
  switch_count: 'Количество стрелочных переводов',
  nearest_station_distance_m: 'До ближайшей станции по путям',
};

export function getMetricLabel(name: string): string {
  return Object.hasOwn(METRIC_LABELS, name) ? METRIC_LABELS[name] : name;
}

export const REGION_METRIC_NAMES = [
  'warehouse_count',
  'intersection_count',
  'road_segment_count',
] as const;

export const NODE_METRIC_NAMES = [
  'nearest_warehouse_distance_m',
  'nearby_warehouse_count',
  'nearest_station_distance_m',
  'pagerank',
  'betweenness_centrality',
  'route_fraction',
] as const;

// Значения API остаются в метрах и долях; преобразование применяется при отображении.
const METRIC_FORMATS: Readonly<
  Record<string, { scale: number; unit: string; maximumFractionDigits: number }>
> = {
  nearest_warehouse_distance_m: { scale: 0.001, unit: 'км', maximumFractionDigits: 3 },
  nearest_station_distance_m: { scale: 0.001, unit: 'км', maximumFractionDigits: 3 },
  total_rail_length_km: { scale: 1, unit: 'км', maximumFractionDigits: 3 },
  route_fraction: { scale: 100, unit: '%', maximumFractionDigits: 2 },
};

export function formatMetricValue(name: string, value: number | null | undefined, unit?: string) {
  if (value == null || !Number.isFinite(value)) return 'Не рассчитано';

  const format =
    unit === undefined && Object.hasOwn(METRIC_FORMATS, name) ? METRIC_FORMATS[name] : undefined;
  const number = (value * (format?.scale ?? 1)).toLocaleString('ru-RU', {
    maximumFractionDigits: format?.maximumFractionDigits ?? 6,
  });
  const suffix = unit ?? format?.unit;
  return suffix ? `${number} ${suffix}` : number;
}

// Краткие пояснения выбранной метрики для легенды карты.
const METRIC_DESCRIPTIONS: Readonly<Record<string, string>> = {
  nearest_warehouse_distance_m:
    'Кратчайшее расстояние по дорогам от выбранного склада до другого склада с учётом направления движения. Служебные связи с дорогой в расстояние не входят.',
  nearby_warehouse_count:
    'Число других складов, до которых можно доехать по направленному дорожному маршруту в пределах 2 км. Порог одинаков для всех складов анализа.',
  pagerank: 'Структурная значимость перекрёстка с учётом связей и направлений дорожной сети.',
  betweenness_centrality:
    'Показывает, как часто вершина встречается на кратчайших путях между другими вершинами сети.',
  route_fraction:
    'Доля найденных направленных маршрутов между складами, проходящих через этот перекрёсток. Отображается в процентах.',
};

export function getMetricDescription(name: string): string | undefined {
  return Object.hasOwn(METRIC_DESCRIPTIONS, name) ? METRIC_DESCRIPTIONS[name] : undefined;
}
