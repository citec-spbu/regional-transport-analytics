import { getMetricLabel, NODE_METRIC_NAMES } from '@/entities/analysis';
import styles from './MetricSelect.module.css';

interface MetricSelectProps {
  availableNames: readonly string[];
  value: string;
  onChange: (name: string) => void;
}

export function MetricSelect({ availableNames, value, onChange }: MetricSelectProps) {
  return (
    <div className={styles.root}>
      <select value={value} onChange={(e) => onChange(e.target.value)} className={styles.select}>
        <option value="">Выберите метрику</option>
        {NODE_METRIC_NAMES.map((name) => {
          const available = availableNames.includes(name);
          return (
            <option key={name} value={name} disabled={!available}>
              {getMetricLabel(name)}
              {available ? '' : ' — не рассчитано'}
            </option>
          );
        })}
      </select>
    </div>
  );
}
