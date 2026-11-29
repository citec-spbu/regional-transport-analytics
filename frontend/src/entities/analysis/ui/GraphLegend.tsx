import { NODE_TYPE_LABELS, RAIL_NODE_LABELS } from '../config/graphLabels';
import { getMetricLabel, getMetricDescription, formatMetricValue } from '../config/metricLabels';
import { GRAPH_LINE_STYLES, GRAPH_NODE_COLOR } from '../config/graphStyles';
import { getNodeTypeLabel, getRailNodeKind } from '../lib/graphDisplay';
import { getNodeTransport } from '../lib/graphTransport';
import type { NodeMetricScale } from '../lib/nodeColor';
import type { GraphNode, GraphTransportMode } from '../model/types';
import styles from './GraphLegend.module.css';
import markerStyles from './GraphNodeMarker.module.css';

interface GraphLegendProps {
  colorBy?: string;
  nodes: readonly GraphNode[];
  visibleModes: readonly GraphTransportMode[];
  metricScale: NodeMetricScale;
}

export function GraphLegend({ colorBy, nodes, visibleModes, metricScale }: GraphLegendProps) {
  const { min, max } = metricScale;
  const hasValues = Number.isFinite(min) && Number.isFinite(max);
  const metricLabel = colorBy && getMetricLabel(colorBy);
  const description = colorBy && getMetricDescription(colorBy);
  const railEntries = Object.entries(RAIL_NODE_LABELS).map(([kind, label]) => ({ kind, label }));
  const fallbackRailLabels = new Set(
    nodes
      .filter((node) => getNodeTransport(node) === 'rail' && !getRailNodeKind(node))
      .map(getNodeTypeLabel)
  );
  return (
    <section className={styles.legend} aria-label="Легенда графа">
      <h4 className={styles.title}>Легенда</h4>
      <ul className={styles.items}>
        {visibleModes.includes('road') && (
          <>
            <li className={styles.row}>
              <span
                className={styles.warehouse}
                style={{ backgroundColor: GRAPH_NODE_COLOR }}
                aria-hidden="true"
              />
              <span>{NODE_TYPE_LABELS.warehouse}</span>
            </li>
            <li className={styles.row}>
              <span
                className={styles.nodeSymbol}
                style={{ color: GRAPH_NODE_COLOR }}
                aria-hidden="true"
              >
                <span className={markerStyles.symbol} data-kind="intersection" />
              </span>
              <span>{NODE_TYPE_LABELS.intersection}</span>
            </li>
            <li className={styles.row}>
              <span
                className={styles.road}
                style={{ backgroundColor: GRAPH_LINE_STYLES.road.color }}
                aria-hidden="true"
              />
              <span>Автомобильные участки маршрутов</span>
            </li>
          </>
        )}
        {visibleModes.includes('rail') && (
          <>
            <li className={styles.row}>
              <span
                className={styles.rail}
                style={{ borderColor: GRAPH_LINE_STYLES.rail.color }}
                aria-hidden="true"
              />
              <span>Железнодорожные пути</span>
            </li>
            {[
              ...railEntries,
              ...Array.from(fallbackRailLabels, (label) => ({ kind: undefined, label })),
            ].map(({ kind, label }) => (
              <li key={label} className={styles.row}>
                <span
                  className={styles.nodeSymbol}
                  style={{ color: GRAPH_NODE_COLOR }}
                  aria-hidden="true"
                >
                  <span className={markerStyles.symbol} data-kind={kind} />
                </span>
                <span>{label}</span>
              </li>
            ))}
          </>
        )}
        <li className={styles.row}>
          <span className={styles.selected} aria-hidden="true" />
          <span>Выбранная вершина</span>
        </li>
      </ul>
      {colorBy && metricLabel && (
        <div className={styles.metric}>
          <h4 className={styles.title}>{metricLabel}</h4>
          {description && <p className={styles.description}>{description}</p>}
          {hasValues ? (
            min === max ? (
              <p className={styles.equalValue}>
                <span className={styles.equalColor} aria-hidden="true" />
                Все значения одинаковы: {formatMetricValue(colorBy, min)}
              </p>
            ) : (
              <>
                <div className={styles.gradient} aria-hidden="true" />
                <div className={styles.range}>
                  <span>{formatMetricValue(colorBy, min)}</span>
                  <span>{formatMetricValue(colorBy, max)}</span>
                </div>
              </>
            )
          ) : (
            <p className={styles.note}>Нет данных</p>
          )}
        </div>
      )}
    </section>
  );
}
