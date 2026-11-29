import { DEFAULT_NODE_TYPE_LABEL, NODE_TYPE_LABELS, RAIL_NODE_LABELS } from '../config/graphLabels';
import type { GraphNode, PresentedGraphNode } from '../model/types';
import { getNodeTransport } from './graphTransport';

export function getRailNodeKind(node: GraphNode) {
  const kind = node.attributes?.node_kind;
  if (getNodeTransport(node) === 'rail' && kind && Object.hasOwn(RAIL_NODE_LABELS, kind)) {
    return kind;
  }
}

export function getNodeTypeLabel(node: GraphNode) {
  const railKind = getRailNodeKind(node);
  if (railKind) return RAIL_NODE_LABELS[railKind];

  const type = node.attributes?.object_type;
  return type && Object.hasOwn(NODE_TYPE_LABELS, type)
    ? NODE_TYPE_LABELS[type]
    : DEFAULT_NODE_TYPE_LABEL;
}

export function getNodeTitle(node: PresentedGraphNode) {
  const { attributes } = node;
  const name = getDisplayName(attributes?.name, node);
  if (name) return name;
  if (getRailNodeKind(node) === 'station') {
    const facilityName = getDisplayName(attributes?.facility_name, node);
    if (facilityName) return facilityName;
  }
  return getNodeTypeLabel(node);
}

function getDisplayName(name: string | undefined, node: PresentedGraphNode) {
  const title = typeof name === 'string' ? name.trim() : '';
  const { attributes, originalId } = node;
  if (
    !title ||
    title === originalId ||
    title === attributes?.facility_id ||
    title === attributes?.object_type ||
    (getNodeTransport(node) === 'rail' && title === attributes?.node_kind) ||
    /^(intersection|road_node)_.+$/.test(title)
  ) {
    return;
  }
  return title;
}
