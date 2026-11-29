import { getGraphTransports } from '../lib/graphTransport';
import type {
  AnalysisResult,
  Graph,
  GraphTransportMode,
  Metric,
  PresentedGraphNode,
} from './types';

function getWorkResults(result: AnalysisResult) {
  if (result.work_results?.length) return result.work_results;
  if ((result.working_statuses?.length ?? 0) > 1) return [];
  const { graph, metrics } = result;
  const statusTransport = result.working_statuses?.[0]?.transport_type;
  const inferredTransport = !statusTransport && graph ? getGraphTransports(graph)[0] : undefined;
  return [
    {
      transport_type: statusTransport ?? inferredTransport ?? 'road',
      graph,
      metrics,
    },
  ];
}

export function presentAnalysisResult(result: AnalysisResult | null) {
  const nodes: PresentedGraphNode[] = [];
  const edges: Graph['edges'] = [];
  const nodeMetrics: Metric[] = [];
  const globalMetrics = new Map<GraphTransportMode, Map<string, Metric['value']>>();
  const hasTransportMetadata = !!(result?.working_statuses?.length || result?.work_results?.length);
  let hasGraph = false;

  for (const work of result ? getWorkResults(result) : []) {
    const { graph, metrics, transport_type: mode } = work;
    if (mode === 'sea') continue;
    // Identifiers are local to each transport graph, including metric node references.
    const scopedId = (id: string) => `${mode}:${id}`;
    const totals = new Map<string, Metric['value']>();
    for (const metric of metrics) {
      if (metric.node_id === undefined) totals.set(metric.name, metric.value);
      else nodeMetrics.push({ ...metric, node_id: scopedId(metric.node_id) });
    }
    if (totals.size) globalMetrics.set(mode, totals);
    if (!graph) continue;

    hasGraph = true;
    for (const node of graph.nodes) {
      const facilityId = node.attributes?.facility_id;
      nodes.push({
        ...node,
        id: scopedId(node.id),
        originalId: node.id,
        facilityMetricNodeId:
          typeof facilityId === 'string' && facilityId.length > 0
            ? scopedId(facilityId)
            : undefined,
        attributes:
          hasTransportMetadata && node.attributes?.transport_mode !== mode
            ? { ...node.attributes, transport_mode: mode }
            : node.attributes,
      });
    }
    for (const edge of graph.edges) {
      edges.push({
        ...edge,
        id: scopedId(edge.id),
        source: scopedId(edge.source),
        target: scopedId(edge.target),
        attributes:
          hasTransportMetadata && edge.attributes?.transport_mode !== mode
            ? { ...edge.attributes, transport_mode: mode }
            : edge.attributes,
      });
    }
  }

  return { graph: hasGraph ? { nodes, edges } : null, nodeMetrics, globalMetrics };
}
