import { useRef, useState } from 'react';
import type { LatLngTuple, Map as LeafletMap } from 'leaflet';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { AppSidebar } from '@/widgets/app-layout';
import { MapView } from '@/widgets/map-view';
import { analysisRequestErrorMessage } from '@/entities/analysis';
import { useRunAnalysis } from '@/features/run-analysis';
import { SelectArea } from '@/features/select-area';
import { Button, Message, Spinner } from '@/shared/ui';
import type { BBox } from '@/entities/area';
import {
  readRegionIds,
  RegionBoundaries,
  regionSearchParams,
  useRegionBoundaries,
} from '@/entities/region';
import {
  DEFAULT_TRANSPORT_MODES,
  TRANSPORT_MODES,
  TRANSPORT_MODE_LABELS,
  type TransportMode,
} from '@/entities/transport-mode';
import styles from './AnalysisPage.module.css';

export function AnalysisPage() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const regionIds = readRegionIds(searchParams);
  const {
    boundaries,
    error: regionError,
    isLoading: isLoadingBoundaries,
    retry: retryBoundaries,
  } = useRegionBoundaries(regionIds);
  const mapRef = useRef<LeafletMap>(null);
  const [selectedArea, setSelectedArea] = useState<BBox | null>(null);
  const [point1, setPoint1] = useState('');
  const [point2, setPoint2] = useState('');
  const [transports, setTransports] = useState<TransportMode[]>(DEFAULT_TRANSPORT_MODES);
  const { run, isLoading, error } = useRunAnalysis();

  const startAnalysis = async () => {
    const map = mapRef.current;
    if (!map || !boundaries?.length || !selectedArea || !transports.length) return;

    const { lat, lng } = map.getCenter();
    const center: LatLngTuple = [lat, lng];
    const zoom = map.getZoom();
    const receipt = await run(regionIds, selectedArea, transports);
    if (!receipt) return;

    const jobId = receipt.job_id;
    const params = regionSearchParams(regionIds);
    params.set('job_id', jobId);
    navigate(`/result?${params}`, {
      state: { jobId, center, zoom, bounds: selectedArea, transports },
    });
  };

  const backToRegions = () => {
    const params = regionSearchParams(regionIds);
    navigate(regionIds.length ? `/start?${params}` : '/start');
  };

  const toggleTransport = (mode: TransportMode) =>
    setTransports((current) =>
      current.includes(mode) ? current.filter((m) => m !== mode) : [...current, mode]
    );

  const [latitude1 = '', longitude1 = ''] = point1.split(',');
  const [latitude2 = '', longitude2 = ''] = point2.split(',');

  const sidebarContent = (
    <>
      <h3 className={styles.title}>Ввод координат</h3>
      <div className={styles.coordinates}>
        <h4>Точка 1</h4>

        <label>
          широта
          <input
            type="text"
            placeholder="59.88"
            value={latitude1}
            onChange={(e) => setPoint1(`${e.target.value},${longitude1}`)}
            className={styles.input}
          />
        </label>

        <label>
          долгота
          <input
            type="text"
            placeholder="29.82"
            value={longitude1}
            onChange={(e) => setPoint1(`${latitude1},${e.target.value}`)}
            className={styles.input}
          />
        </label>
      </div>

      <div className={styles.coordinates}>
        <h4>Точка 2</h4>

        <label>
          широта
          <input
            type="text"
            placeholder="59.89"
            value={latitude2}
            onChange={(e) => setPoint2(`${e.target.value},${longitude2}`)}
            className={styles.input}
          />
        </label>

        <label>
          долгота
          <input
            type="text"
            placeholder="29.83"
            value={longitude2}
            onChange={(e) => setPoint2(`${latitude2},${e.target.value}`)}
            className={styles.input}
          />
        </label>
      </div>

      <div className={styles.transports}>
        <h3 className={styles.title}>Виды транспорта:</h3>
        {TRANSPORT_MODES.map((mode) => (
          <label key={mode} className={styles.transport}>
            <input
              type="checkbox"
              checked={transports.includes(mode)}
              onChange={() => toggleTransport(mode)}
            />{' '}
            {TRANSPORT_MODE_LABELS[mode]}
          </label>
        ))}
      </div>
      <Button className={styles.backButton} onClick={backToRegions}>
        К выбору регионов
      </Button>
    </>
  );

  const hint = !selectedArea
    ? 'Выделите участок карты двумя кликами'
    : !transports.length
      ? 'Выберите хотя бы один вид транспорта'
      : 'Область выбрана';

  return (
    <div className={styles.page}>
      <AppSidebar>{sidebarContent}</AppSidebar>
      <MapView mapRef={mapRef}>
        {boundaries && <RegionBoundaries regions={boundaries} />}
        <SelectArea
          onChange={setSelectedArea}
          point1={point1}
          point2={point2}
          setPoint1={setPoint1}
          setPoint2={setPoint2}
        />
      </MapView>

      <div className={styles.actions}>
        <span className={styles.hint}>{hint}</span>
        {error && <span className={styles.error}>{error}</span>}
        <Button
          onClick={startAnalysis}
          disabled={!boundaries?.length || !selectedArea || !transports.length || isLoading}
        >
          {isLoading ? 'Запуск анализа...' : 'Начать анализ'}
        </Button>
      </div>
      {(!regionIds.length || regionError) && (
        <div className={styles.messageOverlay}>
          <Message
            variant={regionError ? 'error' : undefined}
            title={regionError ? 'Не удалось загрузить границы' : 'Регионы не выбраны'}
            description={
              regionError
                ? analysisRequestErrorMessage(regionError)
                : 'Выберите один или несколько регионов, чтобы задать область анализа.'
            }
            actions={
              <>
                {regionError && <Button onClick={retryBoundaries}>Повторить загрузку</Button>}
                <Button onClick={backToRegions}>К выбору регионов</Button>
              </>
            }
          />
        </div>
      )}
      {isLoadingBoundaries && (
        <div className={styles.messageOverlay}>
          <Message
            title="Загружаем границы регионов"
            description="После загрузки можно будет выбрать область анализа."
            icon={<Spinner text="" />}
          />
        </div>
      )}
      {isLoading && (
        <div className={styles.messageOverlay}>
          <Message
            title="Запускаем анализ"
            description="Отправляем задачу на обработку."
            icon={<Spinner text="" />}
          />
        </div>
      )}
    </div>
  );
}
