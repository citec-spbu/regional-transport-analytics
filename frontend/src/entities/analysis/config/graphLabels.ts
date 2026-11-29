import type { RailNodeKind } from '../model/types';

export const NODE_TYPE_LABELS = {
  warehouse: 'Склад',
  intersection: 'Перекрёсток',
  road_node: 'Узел дорожной сети',
  rail_node: 'Узел железнодорожной сети',
  rail_facility: 'Железнодорожный объект',
};

export const DEFAULT_NODE_TYPE_LABEL = 'Объект транспортной сети';

export const RAIL_NODE_LABELS = {
  station: 'Железнодорожная станция',
  terminal: 'Железнодорожный терминал',
  switch: 'Стрелочный перевод',
  junction: 'Узел соединения путей',
  endpoint: 'Конец пути',
  buffer_stop: 'Тупиковый упор',
  boundary: 'Точка на границе области анализа',
  crossing: 'Пересечение железнодорожных путей',
  intermediate: 'Промежуточный узел железнодорожной сети',
} satisfies Record<RailNodeKind, string>;
