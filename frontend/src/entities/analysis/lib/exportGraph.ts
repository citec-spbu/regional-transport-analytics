import type { Graph, GraphEdge, GraphNode } from '../model/types';

type Cell = string | number | boolean | null | undefined;

function quoteCsv(value: Cell): string {
  const text = value == null ? '' : String(value);
  return `"${text.replaceAll('"', '""')}"`;
}

function serializeAttributes(value: object | undefined): string {
  return value ? JSON.stringify(value) : '';
}

function nodeRow(node: GraphNode): Cell[] {
  return [
    'node',
    node.id,
    node.position[0],
    node.position[1],
    '',
    '',
    '',
    node.attributes?.object_type,
    node.attributes?.transport_mode,
    '',
    '',
    '',
    '',
    serializeAttributes(node.attributes),
  ];
}

function edgeRow(edge: GraphEdge): Cell[] {
  return [
    'edge',
    edge.id,
    '',
    '',
    edge.source,
    edge.target,
    edge.segment_id,
    edge.attributes?.edge_type,
    edge.attributes?.transport_mode,
    edge.attributes?.length_m,
    edge.attributes?.oneway,
    edge.attributes?.routes_count,
    edge.geometry ? JSON.stringify(edge.geometry) : '',
    serializeAttributes(edge.attributes),
  ];
}

function download(content: string, filename: string, mimeType: string): void {
  const blobUrl = URL.createObjectURL(new Blob([content], { type: mimeType }));
  const link = document.createElement('a');
  link.href = blobUrl;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(blobUrl);
}

export function exportGraphCsv(graph: Graph, jobId: string): void {
  const headers = [
    'record_type',
    'id',
    'longitude',
    'latitude',
    'source',
    'target',
    'segment_id',
    'object_or_edge_type',
    'transport_mode',
    'length_m',
    'oneway',
    'routes_count',
    'geometry',
    'attributes',
  ];
  const rows = [headers, ...graph.nodes.map(nodeRow), ...graph.edges.map(edgeRow)];
  const csv = rows.map((row) => row.map(quoteCsv).join(',')).join('\r\n');
  download(`\uFEFF${csv}`, `analysis-${jobId}.csv`, 'text/csv;charset=utf-8');
}
