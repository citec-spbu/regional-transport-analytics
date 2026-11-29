import type { GraphNode, Metric } from '../model/types';
import { getMetricLabel } from './metricLabels';
import { getNodeTransport } from '../lib/graphTransport';

const warehouseMetrics = ['nearest_warehouse_distance_m', 'nearby_warehouse_count'];
const intersectionMetrics = ['pagerank', 'betweenness_centrality', 'route_fraction'];

export function getNodeMetricRows(node: GraphNode, metrics: readonly Metric[]) {
  const values = new Map(
    metrics.filter((metric) => metric.node_id === node.id).map(({ name, value }) => [name, value])
  );
  const kind = node.attributes?.object_type;
  const knownNames =
    kind === 'warehouse' ? warehouseMetrics : kind === 'intersection' ? intersectionMetrics : [];
  const isRoad = getNodeTransport(node) === 'road';
  const degree = node.attributes?.physical_degree;
  if (!isRoad && degree !== undefined && !values.has('physical_degree'))
    values.set('physical_degree', degree);
  const names = isRoad ? knownNames : new Set([...knownNames, ...values.keys()]);

  return Array.from(names, (id) => ({
    id,
    label: getMetricLabel(id),
    value: values.get(id) ?? null,
  }));
}
