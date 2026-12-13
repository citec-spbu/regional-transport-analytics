import type { Position } from '@/shared/api';

export const FINAL_JOB_STATES = ['completed', 'failed', 'canceled'] as const;

export type JobState =
  'queued' | 'running' | 'cancel_requested' | (typeof FINAL_JOB_STATES)[number];

export interface AnalysisFailure {
  code: string;
  message: string;
}

export interface AnalysisWorkingStatus {
  transport_type: AnalysisTransport;
  graph_available: boolean;
  metrics_available: boolean;
  error?: AnalysisFailure;
}

export interface AnalysisStatus {
  job_id: string;
  status: JobState;
  working_statuses?: AnalysisWorkingStatus[];
  error?: AnalysisFailure;
}

type Attributes = Record<string, unknown>;

export const GRAPH_TRANSPORT_MODES = ['road', 'rail'] as const;
export type GraphTransportMode = (typeof GRAPH_TRANSPORT_MODES)[number];
export type AnalysisTransport = GraphTransportMode | 'sea';
export type RailNodeKind =
  | 'switch'
  | 'junction'
  | 'endpoint'
  | 'boundary'
  | 'station'
  | 'terminal'
  | 'buffer_stop'
  | 'crossing'
  | 'intermediate';

export interface NodeSelection {
  id: string;
}

export interface GraphNode {
  id: string;
  position: Position;
  attributes?: Attributes & {
    object_type?: 'warehouse' | 'intersection' | 'road_node' | 'rail_node' | 'rail_facility';
    transport_mode?: GraphTransportMode;
    node_kind?: RailNodeKind;
    physical_degree?: number;
    name?: string;
    facility_name?: string;
    facility_id?: string;
    connection_status?: string;
    is_isolated?: boolean;
    isolation_reason?: string;
  };
}

export interface PresentedGraphNode extends GraphNode {
  originalId: string;
  facilityMetricNodeId?: string;
}

export interface GraphEdge {
  segment_id?: string;
  id: string;
  source: string;
  target: string;
  geometry?: Position[];
  attributes?: Attributes & {
    edge_type?: 'road' | 'access_connector';
    transport_mode?: GraphTransportMode;
    length_m?: number;
    oneway?: boolean;
    routes_count?: number;
  };
}

export interface Graph {
  nodes: GraphNode[];
  edges: GraphEdge[];
}

export interface Metric {
  node_id?: string;
  name: string;
  value: number | null;
}

interface AnalysisPayload {
  graph: Graph | null;
  metrics: Metric[];
}

export interface AnalysisWorkResult extends AnalysisPayload {
  transport_type: AnalysisTransport;
}

export interface AnalysisResult extends AnalysisStatus, AnalysisPayload {
  region_ids: string[];
  work_results?: AnalysisWorkResult[];
}

export function isFinalState(state: JobState): boolean {
  return (FINAL_JOB_STATES as readonly JobState[]).includes(state);
}

export function selectMetrics(metrics: Metric[]) {
  const globalMetrics = metrics.filter((m) => m.node_id === undefined);
  const metricsByNodeId = new Map<string, Metric[]>();
  for (const metric of metrics) {
    if (metric.node_id === undefined) continue;
    const existing = metricsByNodeId.get(metric.node_id);
    if (existing) existing.push(metric);
    else metricsByNodeId.set(metric.node_id, [metric]);
  }
  return { globalMetrics, metricsByNodeId };
}
