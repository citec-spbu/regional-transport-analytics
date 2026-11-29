import type { RailNodeKind } from '../model/types';

export const GRAPH_NODE_COLOR = '#6D4BD1';

const GRAPH_LINE_COLOR = '#30343B';

export const GRAPH_LINE_STYLES = {
  road: { color: GRAPH_LINE_COLOR, weight: 2 },
  rail: { color: GRAPH_LINE_COLOR, weight: 3, dashArray: '6 4' },
};

export const RAIL_NODE_LABELS: Partial<Record<RailNodeKind, string>> = {
  switch: 'Стрелочный перевод',
  junction: 'Узел соединения путей',
  endpoint: 'Конец пути',
  boundary: 'Вершина на границе области',
  station: 'Станция',
  terminal: 'Терминал',
  buffer_stop: 'Тупиковый упор',
  crossing: 'Железнодорожный переезд',
  intermediate: 'Промежуточная вершина',
};

export function railNodeLabel(kind?: RailNodeKind) {
  return (kind && RAIL_NODE_LABELS[kind]) || 'Железнодорожная вершина';
}
