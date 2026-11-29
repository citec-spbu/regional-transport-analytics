import { useMemo, useState, type ReactNode } from 'react';
import type { LatLngTuple } from 'leaflet';
import type { BBox } from '@/entities/area';
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { AppSidebar } from '@/widgets/app-layout';
import { MapView } from '@/widgets/map-view';
import { RegionBoundary, useRegion, useRegions } from '@/entities/region';
import { MetricSelect } from '@/features/select-metric';
import {
  GraphLayer,
  analysisErrorMessage,
  analysisRequestErrorMessage,
  GraphLegend,
  getGraphTransports,
  getNodeTransport,
  getNodeMetricRows,
  NodeCardOverlay,
  selectMetrics,
  presentAnalysisResult,
  isFinalState,
  getMetricLabel,
  REGION_METRIC_NAMES,
  NODE_METRIC_NAMES,
  formatMetricValue,
  useAnalysisJob,
  type GraphTransportMode,
  type AnalysisTransport,
  type JobState,
  type NodeSelection,
  NodeCard,
  isRetryableAnalysisRequest,
} from '@/entities/analysis';
import { ApiError } from '@/shared/api';
import styles from './ResultPage.module.css';
import { Button, Message, Spinner } from '@/shared/ui';

const STATUS_LABELS: Record<JobState, string> = {
  queued: 'В очереди',
  running: 'Выполняется',
  cancel_requested: 'Отмена запрошена',
  canceled: 'Отменено',
  completed: 'Завершено',
  failed: 'Ошибка',
};

const LAYER_LABELS: Record<GraphTransportMode, string> = {
  road: 'Автодороги',
  rail: 'Железные дороги',
};

const WORK_LABELS: Record<AnalysisTransport, string> = {
  road: 'Автомобильный анализ',
  rail: 'Железнодорожный анализ',
  sea: 'Морской анализ',
};

function readSavedViewport(
  state: unknown,
  jobId: string
): { center: LatLngTuple; zoom: number } | undefined {
  const saved = state as { jobId?: unknown; center?: unknown; zoom?: unknown } | null;
  if (saved?.jobId !== jobId || !Array.isArray(saved.center) || saved.center.length !== 2) return;

  const [lat, lng] = saved.center;
  const { zoom } = saved;
  if (
    typeof lat !== 'number' ||
    typeof lng !== 'number' ||
    typeof zoom !== 'number' ||
    ![lat, lng, zoom].every(Number.isFinite)
  ) {
    return;
  }

  return { center: [lat, lng], zoom };
}

function readSavedBounds(state: unknown, jobId: string): BBox | undefined {
  const saved = state as { jobId?: unknown; bounds?: unknown } | null;

  if (saved?.jobId !== jobId || !saved.bounds || typeof saved.bounds !== 'object') {
    return;
  }

  const bounds = saved.bounds as Record<string, unknown>;
  const { minLat, maxLat, minLng, maxLng } = bounds;

  if (
    typeof minLat !== 'number' ||
    typeof maxLat !== 'number' ||
    typeof minLng !== 'number' ||
    typeof maxLng !== 'number' ||
    ![minLat, maxLat, minLng, maxLng].every(Number.isFinite) ||
    minLat > maxLat ||
    minLng > maxLng
  ) {
    return;
  }

  return { minLat, maxLat, minLng, maxLng };
}

function ResultLayout({ sidebar, children }: { sidebar: ReactNode; children?: ReactNode }) {
  const navigate = useNavigate();
  // const [preview, setPreview] = useState<'warehouse' | 'intersection' | null>('intersection');

  const sidebarContent = (
    <>
      <h3 className={styles.title}>Результаты анализа</h3>
      {sidebar}

      <Button className={styles.newAnalysisButton} onClick={() => navigate('/start')}>
        Новый анализ
      </Button>
    </>
  );

  return (
    <div className={styles.page}>
      <AppSidebar>{sidebarContent}</AppSidebar>
      <div className={styles.content}>{children}</div>
    </div>
  );
}

function JobResult({ jobId }: { jobId: string }) {
  const navigate = useNavigate();
  const { state } = useLocation();
  const viewport = readSavedViewport(state, jobId);
  const bounds = readSavedBounds(state, jobId);
  const {
    status,
    result,
    heartbeatFailure,
    resultFailure,
    isLoadingResult,
    cancellation,
    cancel,
    retryResult,
  } = useAnalysisJob(jobId);

  const requestFailure =
    [heartbeatFailure, resultFailure].find((failure) => failure && !failure.retrying) ??
    heartbeatFailure ??
    resultFailure;

  const requestError = requestFailure?.error ?? null;
  const heartbeatUnavailable = heartbeatFailure?.retrying === false;
  const [searchParams] = useSearchParams();
  const { regions } = useRegions();
  const regionId =
    searchParams.get('region_id') ?? (regions?.length === 1 ? regions[0].region_id : null);
  const [metric, setMetric] = useState('');
  const [selection, setSelection] = useState<NodeSelection | null>(null);
  const [hiddenModes, setHiddenModes] = useState<GraphTransportMode[]>([]);

  const job = status ?? result;
  const workFailures = (job?.working_statuses ?? []).flatMap(({ transport_type, error }) =>
    error && error.code !== 'analysis_canceled'
      ? [{ mode: transport_type, message: analysisErrorMessage(error, transport_type) }]
      : []
  );
  const timeoutMessage =
    job?.error?.code === 'heartbeat_timeout_exceeded' ? analysisErrorMessage(job.error) : null;
  const { graph, nodeMetrics, globalMetrics } = useMemo(
    () => presentAnalysisResult(result),
    [result]
  );
  const { metricsByNodeId } = useMemo(() => selectMetrics(nodeMetrics), [nodeMetrics]);
  const modes = useMemo(() => (graph ? getGraphTransports(graph) : []), [graph]);
  const visibleModes = modes.filter((mode) => !hiddenModes.includes(mode));
  const visibleNodes =
    graph?.nodes.filter((node) => visibleModes.includes(getNodeTransport(node))) ?? [];
  const visibleNodeIds = new Set(
    visibleNodes
      .filter(({ attributes }) => attributes?.object_type !== 'road_node')
      .map(({ id }) => id)
  );
  const availableMetrics = [
    ...new Map(
      nodeMetrics
        .filter(({ node_id }) => node_id !== undefined && visibleNodeIds.has(node_id))
        .map((entry) => [entry.name, entry])
    ).values(),
  ];
  const hasGraph = !!graph?.nodes.length;
  const fallbackRegionId = viewport || hasGraph ? null : regionId;
  const { region: fallbackRegion } = useRegion(fallbackRegionId);
  const selectedNode = selection && visibleNodes.find((node) => node.id === selection.id);
  if (selection && !selectedNode) setSelection(null);

  const setLayerVisibility = (mode: GraphTransportMode, visible: boolean) => {
    setHiddenModes((current) =>
      visible ? current.filter((hidden) => hidden !== mode) : [...current, mode]
    );
    if (!visible && selectedNode && getNodeTransport(selectedNode) === mode) setSelection(null);
  };

  const [longitude, latitude] = selectedNode?.position ?? [];
  const popupPosition = useMemo<[number, number] | null>(
    () => (latitude === undefined || longitude === undefined ? null : [latitude, longitude]),
    [latitude, longitude]
  );
  const notFound = requestError instanceof ApiError && requestError.status === 404;
  const requestFailed = !!requestFailure && !requestFailure.retrying;
  const isFinal = !!job && isFinalState(job.status);
  const canceled = job?.status === 'canceled';
  const failed = job?.status === 'failed';
  const isWaiting = !requestFailed && !hasGraph && (!isFinal || isLoadingResult);
  const savedAnalysis = state as { jobId?: unknown; transports?: unknown } | null;
  const requestedTransports =
    savedAnalysis?.jobId === jobId && Array.isArray(savedAnalysis.transports)
      ? savedAnalysis.transports
      : [];
  const reportedTransports = job?.working_statuses?.map(({ transport_type }) => transport_type);
  const selectedModes = reportedTransports?.length ? reportedTransports : requestedTransports;
  const panelModes = [...new Set([...selectedModes, ...modes, ...globalMetrics.keys()])].filter(
    (mode): mode is GraphTransportMode => mode === 'road' || mode === 'rail'
  );
  const legendModes = isWaiting && !isFinal ? panelModes : visibleModes;
  const showRequestFailure = !canceled && requestFailed && !hasGraph;
  const changeArea = <Button onClick={() => navigate('/start')}>Начать новый анализ</Button>;
  const cancelControl = job && !isFinal && cancellation.type !== 'already_finished' && (
    <Button
      disabled={cancellation.type === 'sending' || job.status === 'cancel_requested'}
      onClick={cancel}
    >
      {job.status === 'cancel_requested'
        ? 'Отмена запрошена'
        : cancellation.type === 'sending'
          ? 'Отправляем запрос на отмену…'
          : 'Отменить анализ'}
    </Button>
  );
  const retryResultControl =
    resultFailure && !resultFailure.retrying && isRetryableAnalysisRequest(resultFailure.error) ? (
      <Button onClick={retryResult}>Повторить загрузку результата</Button>
    ) : null;
  const waitingTitle = requestError
    ? 'Восстанавливаем соединение'
    : isFinal
      ? 'Загружаем результат анализа'
      : job?.status === 'queued'
        ? 'Анализ в очереди'
        : job?.status === 'cancel_requested'
          ? 'Ожидаем отмены анализа'
          : job?.status === 'running'
            ? 'Выполняется анализ'
            : 'Получаем состояние задачи';

  const sidebar = notFound ? (
    <p className={styles.error}>Задача не найдена. Запустите новый анализ.</p>
  ) : (
    <>
      <p className={styles.status} data-status={job?.status} role="status">
        Статус: {job ? STATUS_LABELS[job.status] : 'подключение...'}
      </p>
      {workFailures.map(({ mode, message }) => (
        <p className={styles.error} key={mode}>
          {WORK_LABELS[mode]}. {message}
        </p>
      ))}
      {timeoutMessage && <p className={styles.error}>{timeoutMessage}</p>}
      {graph && heartbeatFailure && (
        <p className={styles.warning} role="alert">
          Не удалось обновить статус. {analysisRequestErrorMessage(heartbeatFailure.error)}
        </p>
      )}
      {(graph || canceled) && resultFailure && (
        <>
          <p className={styles.warning} role="alert">
            Не удалось загрузить результат. {analysisRequestErrorMessage(resultFailure.error)}
          </p>
          {retryResultControl}
        </>
      )}
      {cancellation.type === 'failed' && (
        <p className={styles.warning} role="alert">
          Не удалось отменить анализ. {analysisRequestErrorMessage(cancellation.error)}
        </p>
      )}
      {cancellation.type === 'already_finished' && (
        <p role="status">{analysisRequestErrorMessage(cancellation.error)}</p>
      )}
      {job?.status === 'cancel_requested' && (
        <p role="status">Отмена запрошена. Ожидаем подтверждения сервера.</p>
      )}
      {!isWaiting && !showRequestFailure && cancelControl}
      {job?.status === 'canceled' && hasGraph && (
        <p role="status">Анализ отменён. Доступен ранее построенный граф.</p>
      )}
      {graph && !graph.nodes.length && <p>Граф в выбранной области пуст.</p>}

      {panelModes.length > 0 && (
        <fieldset className={styles.layers}>
          <legend>Слои карты</legend>
          {panelModes.map((mode) => (
            <label key={mode}>
              <input
                type="checkbox"
                checked={!hiddenModes.includes(mode)}
                disabled={!modes.includes(mode)}
                onChange={(event) => setLayerVisibility(mode, event.target.checked)}
              />
              {LAYER_LABELS[mode]}
            </label>
          ))}
        </fieldset>
      )}

      <MetricSelect
        names={[...new Set([...NODE_METRIC_NAMES, ...availableMetrics.map(({ name }) => name)])]}
        metrics={availableMetrics}
        value={metric}
        onChange={setMetric}
      />
      {panelModes.map((mode) => {
        const values = globalMetrics.get(mode);
        const names =
          mode === 'road'
            ? REGION_METRIC_NAMES
            : ['station_count', 'switch_count', 'total_rail_length_km'];
        const work = job?.working_statuses?.find(({ transport_type }) => transport_type === mode);
        const waitingForMetrics =
          !isFinal && !requestFailed && !work?.error && !work?.metrics_available;
        return (
          <section key={mode}>
            <h4>Показатели · {LAYER_LABELS[mode]}</h4>
            <table className={styles.metricsTable}>
              <thead>
                <tr>
                  <th scope="col">Показатель</th>
                  <th scope="col">Значение</th>
                </tr>
              </thead>
              <tbody>
                {[...new Set([...names, ...(values?.keys() ?? [])])].map((name) => (
                  <tr key={name}>
                    <th scope="row">{getMetricLabel(name)}</th>
                    <td>
                      {waitingForMetrics && !values?.has(name)
                        ? 'Ожидаем расчёт'
                        : formatMetricValue(name, values?.get(name))}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
        );
      })}
    </>
  );

  return (
    <ResultLayout sidebar={sidebar}>
      <MapView
        dimTiles={hasGraph && visibleModes.length > 0}
        center={viewport?.center}
        zoom={viewport?.zoom}
        bounds={bounds}
        showRegions={false}
        legend={
          legendModes.length > 0 && (
            <GraphLegend
              colorBy={metric || undefined}
              nodes={visibleNodes}
              visibleModes={legendModes}
              metrics={nodeMetrics}
            />
          )
        }
      >
        {fallbackRegion && fallbackRegion.region_id === fallbackRegionId && (
          <RegionBoundary region={fallbackRegion} />
        )}
        {graph && (
          <GraphLayer
            metrics={nodeMetrics}
            graph={graph}
            visibleModes={visibleModes}
            colorBy={metric || undefined}
            selection={selection}
            onNodeSelect={setSelection}
          />
        )}
        {selectedNode && popupPosition && (
          <NodeCardOverlay position={popupPosition}>
            <NodeCard
              node={{
                id: selectedNode.originalId,
                kind: selectedNode.attributes?.object_type,
                railKind: selectedNode.attributes?.node_kind,
                name: selectedNode.attributes?.name,
                connectionStatus: selectedNode.attributes?.is_isolated
                  ? (selectedNode.attributes.isolation_reason ?? 'Изолирован')
                  : selectedNode.attributes?.connection_status,
              }}
              metrics={getNodeMetricRows(selectedNode, metricsByNodeId.get(selectedNode.id) ?? [])}
              onClose={() => setSelection(null)}
            />
          </NodeCardOverlay>
        )}
      </MapView>
      {isWaiting && (
        <div className={styles.overlay}>
          <Message
            title={waitingTitle}
            description={
              requestError
                ? `${analysisRequestErrorMessage(requestError)} Повторяем запрос автоматически.`
                : isFinal
                  ? 'Получаем доступный граф и показатели.'
                  : job?.status === 'cancel_requested'
                    ? 'Запрос на отмену отправлен. Дождитесь подтверждения сервера.'
                    : 'Ожидаем готовности графа выбранной территории.'
            }
            icon={<Spinner text="" />}
            actions={cancelControl}
          />
        </div>
      )}
      {showRequestFailure && requestFailure && (
        <div className={styles.overlay}>
          <Message
            title={
              notFound
                ? 'Анализ не найден'
                : heartbeatUnavailable
                  ? 'Не удалось обновить статус анализа'
                  : 'Не удалось получить результат'
            }
            variant="error"
            description={analysisRequestErrorMessage(requestFailure.error)}
            actions={
              <>
                {cancelControl}
                {retryResultControl}
                {changeArea}
              </>
            }
          />
        </div>
      )}
      {!hasGraph && !isLoadingResult && (canceled || (!requestFailed && isFinal && !!result)) && (
        <div className={styles.overlay}>
          <Message
            title={
              canceled
                ? 'Анализ отменён'
                : failed
                  ? 'Не удалось выполнить анализ'
                  : 'Данные не найдены'
            }
            variant={canceled ? 'canceled' : failed ? 'error' : undefined}
            description={
              (canceled ? timeoutMessage : workFailures[0]?.message) ??
              (canceled
                ? 'Можно изменить параметры и запустить анализ снова.'
                : failed
                  ? 'Не удалось завершить анализ. Попробуйте запустить его снова.'
                  : 'В выбранной области не найдено объектов. Измените область или параметры анализа.')
            }
            actions={changeArea}
          />
        </div>
      )}
    </ResultLayout>
  );
}

export function ResultPage() {
  const [searchParams] = useSearchParams();
  const jobId = searchParams.get('job_id');

  if (!jobId) {
    return (
      <ResultLayout
        sidebar={<p className={styles.error}>Нет данных анализа. Запустите новый анализ.</p>}
      >
        <MapView showRegions={false} />
        <div className={styles.overlay}>
          <Message
            title="Нет данных анализа"
            description="Выберите область и запустите анализ, чтобы увидеть граф."
          />
        </div>
      </ResultLayout>
    );
  }

  return <JobResult key={jobId} jobId={jobId} />;
}
