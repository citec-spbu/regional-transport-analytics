import type { GraphTransportMode } from '../model/types';

const METRIC_LABELS = {
  warehouse_count: 'Количество складов',
  intersection_count: 'Количество перекрёстков',
  road_segment_count: 'Количество дорожных участков',
  component_count: 'Количество компонент связности',
  connected_components_count: 'Количество компонент связности',
  node_count: 'Общее количество вершин графа',
  road_node_count: 'Количество технических узлов дорожной сети',
  directed_road_edge_count: 'Количество направленных дорожных рёбер',
  access_connector_count: 'Количество направленных служебных связей с дорогой',
  vertex_count: 'Общее количество вершин графа',
  edge_count: 'Общее количество рёбер графа',
  total_routes_count: 'Количество рассмотренных направлений между складами',
  found_routes_count: 'Количество найденных направленных маршрутов',
  warehouses_without_routes_count: 'Количество складов без найденных маршрутов',
  total_rail_length_km: 'Общая длина железнодорожных путей',
  station_count: 'Количество подключённых станций',
  switch_count: 'Количество стрелочных переводов',
  avg_degree: 'Средняя степень вершины',
  nearest_warehouse_distance_m: 'Расстояние до ближайшего склада по дорогам',
  nearby_warehouse_count: 'Количество складов в пределах 2 км по дорогам',
  pagerank: 'PageRank',
  betweenness_centrality: 'Центральность по посредничеству',
  route_fraction: 'Доля складских маршрутов',
  nearest_station_distance_m: 'До ближайшей другой станции по рельсам',
  physical_degree: 'Степень вершины',
};

type MetricName = keyof typeof METRIC_LABELS;

function isKnownMetric(name: string): name is MetricName {
  return Object.hasOwn(METRIC_LABELS, name);
}

export function getMetricLabel(name: string): string | undefined {
  return isKnownMetric(name) ? METRIC_LABELS[name] : undefined;
}

const REGION_METRIC_NAMES = [
  'warehouse_count',
  'intersection_count',
  'road_segment_count',
  'node_count',
  'road_node_count',
  'directed_road_edge_count',
  'access_connector_count',
  'edge_count',
  'total_routes_count',
  'found_routes_count',
  'warehouses_without_routes_count',
  'total_rail_length_km',
  'station_count',
  'switch_count',
  'avg_degree',
] as const satisfies readonly MetricName[];

const EXPECTED_REGION_METRICS: Readonly<Record<GraphTransportMode, readonly MetricName[]>> = {
  road: ['warehouse_count', 'intersection_count', 'road_segment_count'],
  rail: ['station_count', 'switch_count', 'total_rail_length_km'],
};

export function getRegionMetricRows(
  mode: GraphTransportMode,
  values: ReadonlyMap<string, number | null> | undefined
) {
  const names = mode === 'road' ? EXPECTED_REGION_METRICS.road : REGION_METRIC_NAMES;
  return names.flatMap((name) => {
    const id = name === 'node_count' && !values?.has(name) ? 'vertex_count' : name;
    const value = values?.get(id);
    return value !== undefined || EXPECTED_REGION_METRICS[mode].includes(name)
      ? [{ id, label: METRIC_LABELS[id], value }]
      : [];
  });
}

export const NODE_METRIC_NAMES = [
  'nearest_warehouse_distance_m',
  'nearby_warehouse_count',
  'nearest_station_distance_m',
  'pagerank',
  'betweenness_centrality',
  'route_fraction',
  'physical_degree',
] as const satisfies readonly MetricName[];

export type NodeMetricName = (typeof NODE_METRIC_NAMES)[number];

export function isFiniteMetricValue(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

// Значения API остаются в метрах и долях; преобразование применяется при отображении.
const METRIC_FORMATS: Readonly<
  Record<string, { scale: number; unit: string; maximumFractionDigits: number }>
> = {
  nearest_warehouse_distance_m: { scale: 0.001, unit: 'км', maximumFractionDigits: 3 },
  nearest_station_distance_m: { scale: 0.001, unit: 'км', maximumFractionDigits: 3 },
  total_rail_length_km: { scale: 1, unit: 'км', maximumFractionDigits: 3 },
  route_fraction: { scale: 100, unit: '%', maximumFractionDigits: 2 },
};

export function formatMetricValue(name: string, value: unknown) {
  if (!isFiniteMetricValue(value)) return 'Не рассчитано';

  const format = Object.hasOwn(METRIC_FORMATS, name) ? METRIC_FORMATS[name] : undefined;
  const number = (value * (format?.scale ?? 1)).toLocaleString('ru-RU', {
    maximumFractionDigits: format?.maximumFractionDigits ?? 6,
  });
  return format ? `${number} ${format.unit}` : number;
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
