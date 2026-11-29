import { formatMetricValue, getMetricLabel } from '../config/metricLabels';
import type { NodeMetricRow } from '../config/nodeMetrics';
import styles from './NodeCard.module.css';

interface NodeCardProps {
  title: string;
  typeLabel: string;
  metrics: readonly NodeMetricRow[];
  onClose: () => void;
}

export function NodeCard({ title, typeLabel, metrics, onClose }: NodeCardProps) {
  return (
    <section className={styles.card} aria-label={`Карточка: ${title}`}>
      <div className={styles.header}>
        <h3>{title}</h3>
        <button type="button" className={styles.closeButton} aria-label="Закрыть" onClick={onClose}>
          ×
        </button>
      </div>

      {typeLabel !== title && <p className={styles.details}>{typeLabel}</p>}

      {metrics.length > 0 ? (
        <table className={styles.metricsTable} aria-label="Показатели вершины">
          <thead>
            <tr>
              <th scope="col">Показатель</th>
              <th scope="col">Значение</th>
            </tr>
          </thead>
          <tbody>
            {metrics.map(({ id, value }) => (
              <tr key={id}>
                <th scope="row">{getMetricLabel(id)}</th>
                <td>{formatMetricValue(id, value)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p className={styles.details}>Нет данных о метриках</p>
      )}
    </section>
  );
}
