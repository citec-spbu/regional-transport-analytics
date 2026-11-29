import { formatMetricValue } from '../config/metricLabels';
import { railNodeLabel } from '../config/graphStyles';
import type { GraphNode, RailNodeKind } from '../model/types';
import styles from './NodeCard.module.css';

type NodeKind = NonNullable<NonNullable<GraphNode['attributes']>['object_type']>;

interface NodeMetric {
  id: string;
  label: string;
  value?: number | null;
  unit?: string;
}

interface NodeCardProps {
  node: {
    id: string;
    kind?: NodeKind;
    railKind?: RailNodeKind;
    name?: string;
    connectionStatus?: string;
  };
  metrics: NodeMetric[];
  onClose: () => void;
}

// надо подумать над подписями
const KIND_LABELS: Record<Exclude<NodeKind, 'rail_node'>, string> = {
  road_node: 'Просто дорога',
  warehouse: 'Склад',
  intersection: 'Перекрёсток',
  rail_facility: 'Железнодорожная станция',
};

export function NodeCard({ node, metrics, onClose }: NodeCardProps) {
  const kindLabel =
    node.kind === 'rail_node'
      ? railNodeLabel(node.railKind)
      : node.kind
        ? KIND_LABELS[node.kind]
        : 'Вершина графа';
  const title = node.name?.trim() || kindLabel;

  return (
    <section className={styles.card} aria-label={`Карточка: ${title}`}>
      <div className={styles.header}>
        <h3>{title}</h3>
        <button type="button" className={styles.closeButton} aria-label="Закрыть" onClick={onClose}>
          ×
        </button>
      </div>

      <p className={styles.details}>
        {kindLabel} · ID: {node.id}
      </p>

      {node.connectionStatus && (
        <p className={styles.details}>Подключение: {node.connectionStatus}</p>
      )}

      {metrics.length > 0 ? (
        <table className={styles.metricsTable} aria-label="Показатели вершины">
          <thead>
            <tr>
              <th scope="col">Показатель</th>
              <th scope="col">Значение</th>
            </tr>
          </thead>
          <tbody>
            {metrics.map(({ id, label, value, unit }) => (
              <tr key={id}>
                <th scope="row">{label}</th>
                <td>{formatMetricValue(id, value, unit)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p className={styles.details}>Для этой вершины нет показателей.</p>
      )}
    </section>
  );
}
