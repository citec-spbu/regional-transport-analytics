import { getRailNodeKind } from '../lib/graphDisplay';
import { getNodeTransport } from '../lib/graphTransport';
import type { Metric, PresentedGraphNode } from '../model/types';
import { isFiniteMetricValue, type NodeMetricName } from './metricLabels';

const OBJECT_METRICS = {
  warehouse: ['nearest_warehouse_distance_m', 'nearby_warehouse_count'],
  intersection: ['pagerank', 'betweenness_centrality', 'route_fraction'],
} as const satisfies Record<string, readonly NodeMetricName[]>;

type MetricsByNodeId = ReadonlyMap<string, readonly Metric[]>;

export interface NodeMetricRow {
  id: NodeMetricName;
  value: Metric['value'];
}

export function getNodeMetricRows(
  node: PresentedGraphNode,
  metricsByNodeId: MetricsByNodeId
): NodeMetricRow[] {
  const { id, attributes, facilityMetricNodeId } = node;
  const ownMetrics = metricsByNodeId.get(id) ?? [];
  const type = attributes?.object_type;
  const rows: NodeMetricRow[] = [];

  if (getNodeTransport(node) === 'rail') {
    const kind = getRailNodeKind(node);
    if (kind === 'station') {
      const distance = 'nearest_station_distance_m';
      const facilityMetric = facilityMetricNodeId
        ? metricsByNodeId.get(facilityMetricNodeId)?.find((metric) => metric.name === distance)
        : undefined;
      const metric =
        facilityMetric ??
        (type === 'rail_facility'
          ? ownMetrics.find((entry) => entry.name === distance)
          : undefined);
      if (metric) rows.push({ id: distance, value: metric.value });
    }
    if (kind === 'switch') {
      const centrality = 'betweenness_centrality';
      const metric = ownMetrics.find((entry) => entry.name === centrality);
      if (metric) rows.push({ id: centrality, value: metric.value });
    }
    const degree = attributes?.physical_degree;
    if (isFiniteMetricValue(degree)) rows.push({ id: 'physical_degree', value: degree });
    return rows;
  }

  if (type === 'warehouse' || type === 'intersection') {
    for (const name of OBJECT_METRICS[type]) {
      const metric = ownMetrics.find((entry) => entry.name === name);
      if (metric) rows.push({ id: name, value: metric.value });
    }
  }
  return rows;
}

export function getNodeMetricValues(
  nodes: readonly PresentedGraphNode[],
  metricsByNodeId: MetricsByNodeId
) {
  const byMetric = new Map<string, Map<string, number>>();
  for (const node of nodes) {
    for (const { id, value } of getNodeMetricRows(node, metricsByNodeId)) {
      if (!isFiniteMetricValue(value)) continue;
      const values = byMetric.get(id) ?? new Map<string, number>();
      values.set(node.id, value);
      byMetric.set(id, values);
    }
  }
  return byMetric;
}
