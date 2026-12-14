import { useRef, useState } from 'react';
import type { ChangeEvent } from 'react';
import { analysisRequestErrorMessage } from '@/entities/analysis';
import { AppSidebar } from '@/widgets/app-layout';
import styles from './StartPage.module.css';
import { MapView } from '@/widgets/map-view';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { Button, Message } from '@/shared/ui';
import { ApiError } from '@/shared/api';
import {
  readRegionIds,
  RegionBoundaries,
  regionSearchParams,
  updateRegion,
  uploadRegion,
  useRegionBoundaries,
  useRegions,
} from '@/entities/region';
import { getRegionUploadError, validateRegionFile } from '../lib/regionUpload';

type UploadStatus =
  | { type: 'idle' | 'loading' }
  | { type: 'conflict'; file: File; regionId: string }
  | { type: 'success' | 'error'; message: string };

export function StartPage() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();

  const steps = [
    {
      title: 'Добро пожаловать!',
      description:
        'Сервис помогает исследовать связи между логистическими объектами выбранной территории. Постройте граф транспортной сети и изучите её показатели.',
    },
    {
      title: 'Назначение',
      description:
        'Цель — представить логистические объекты и потенциальные транспортные связи между ними, чтобы анализировать структуру и доступность транспортно-логистической сети одного или нескольких регионов.',
    },
  ];
  const [step, setStep] = useState(0);
  const currentStep = steps[step];

  const [fields, setFields] = useState(() => {
    const regionIds = readRegionIds(searchParams);
    return (regionIds.length ? regionIds : ['']).map((regionId, key) => ({ key, regionId }));
  });
  const nextFieldKey = useRef(fields.length);
  const [uploadStatus, setUploadStatus] = useState<UploadStatus>({ type: 'idle' });
  const fileInput = useRef<HTMLInputElement>(null);
  const { regions, error: listError, addRegion, retry: retryRegionList } = useRegions();
  const regionIds = fields.map(({ regionId }) => regionId).filter(Boolean);
  const selectedIds = new Set(regionIds);
  const {
    boundaries,
    error: regionError,
    isLoading,
    retry: retryRegion,
  } = useRegionBoundaries(regionIds);
  const isUploading = uploadStatus.type === 'loading';
  const awaitingConfirmation = uploadStatus.type === 'conflict';
  const hasEmptyField = regionIds.length < fields.length;
  const hasFreeRegion = regions?.some(({ region_id }) => !selectedIds.has(region_id));

  function selectRegion(key: number, regionId: string) {
    setFields((current) =>
      current.some((field) => field.key !== key && field.regionId === regionId)
        ? current
        : current.map((field) => (field.key === key ? { ...field, regionId } : field))
    );
  }

  function addRegionField() {
    if (hasEmptyField || !hasFreeRegion) return;
    const key = nextFieldKey.current++;
    setFields((current) =>
      current.some(({ regionId }) => !regionId) ? current : [...current, { key, regionId: '' }]
    );
  }

  async function handleFileChange(event: ChangeEvent<HTMLInputElement>) {
    const input = event.currentTarget;
    const file = input.files?.[0];
    input.value = '';
    if (!file || isUploading) return;

    setUploadStatus({ type: 'loading' });
    const validationError = await validateRegionFile(file);
    if (validationError) {
      setUploadStatus({ type: 'error', message: validationError });
      return;
    }

    await saveRegion(file);
  }

  async function saveRegion(file: File, replaceId?: string) {
    setUploadStatus({ type: 'loading' });
    try {
      const uploaded = replaceId ? await updateRegion(replaceId, file) : await uploadRegion(file);
      const { region_id: regionId } = uploaded;
      if (!replaceId || !regions?.some((region) => region.region_id === regionId)) {
        addRegion({ region_id: regionId, name: file.name });
      }
      if (replaceId) retryRegion();
      const key = nextFieldKey.current++;
      setFields((current) => {
        if (current.some((field) => field.regionId === regionId)) return current;
        const empty = current.find((field) => !field.regionId);
        return empty
          ? current.map((field) => (field.key === empty.key ? { ...field, regionId } : field))
          : [...current, { key, regionId }];
      });
      setUploadStatus({
        type: 'success',
        message: replaceId ? 'Границы региона обновлены' : 'Регион загружен',
      });
    } catch (uploadError) {
      if (uploadError instanceof ApiError && uploadError.status === 409) {
        if (!replaceId && uploadError.code === 'region_already_exists' && uploadError.regionId) {
          setUploadStatus({ type: 'conflict', file, regionId: uploadError.regionId });
          return;
        }
        if (uploadError.code === 'region_conflict') retryRegion();
      }
      setUploadStatus({ type: 'error', message: getRegionUploadError(uploadError) });
    }
  }

  const sidebarContent = (
    <div className={styles.panel}>
      <h1 className={styles.title}>Загрузите регион</h1>

      <p className={styles.description}>Исследуйте связи транспортной сети выбранной территории.</p>

      <div className={styles.uploadZone}>
        <p id="region-file-hint" className={styles.hint}>
          Выберите GeoJSON с границей региона размером до 20 МБ.
        </p>
        <input
          ref={fileInput}
          type="file"
          accept=".geojson,.json,application/geo+json,application/json"
          onChange={handleFileChange}
          disabled={isUploading || awaitingConfirmation}
          hidden
        />
        {awaitingConfirmation ? (
          <>
            <p role="alert">
              Регион «{uploadStatus.file.name}» уже существует. Заменить его границы данными из
              нового файла?
            </p>
            <div className={styles.confirmActions}>
              <Button onClick={() => saveRegion(uploadStatus.file, uploadStatus.regionId)}>
                Заменить
              </Button>
              <Button
                className={styles.cancelReplace}
                onClick={() => setUploadStatus({ type: 'idle' })}
              >
                Отмена
              </Button>
            </div>
          </>
        ) : (
          <Button
            aria-describedby="region-file-hint"
            disabled={isUploading}
            onClick={() => fileInput.current?.click()}
          >
            Выбрать файл
          </Button>
        )}
        {isUploading && <p role="status">Загружаем регион…</p>}
        {uploadStatus.type === 'success' && (
          <p className={styles.uploadSuccess} role="status">
            {uploadStatus.message}
          </p>
        )}
        {uploadStatus.type === 'error' && (
          <p className={styles.error} role="alert">
            {uploadStatus.message}
          </p>
        )}
      </div>

      <div className={styles.regionFields}>
        {fields.map(({ key, regionId }, index) => {
          const options = regions?.filter(
            ({ region_id }) => region_id === regionId || !selectedIds.has(region_id)
          );
          return (
            <div className={styles.regionField} key={key}>
              <label>
                {index === 0 ? 'Выберите загруженный регион' : `Регион ${index + 1}`}
                <select
                  className={styles.select}
                  value={regionId}
                  onChange={(e) => selectRegion(key, e.target.value)}
                  disabled={!regions?.length}
                >
                  <option value="" disabled={fields.length > 1}>
                    {regions?.length
                      ? 'Выберите регион'
                      : listError
                        ? 'Список регионов недоступен'
                        : regions
                          ? 'Регионов пока нет'
                          : 'Загрузка…'}
                  </option>
                  {regionId && !options?.some(({ region_id }) => region_id === regionId) && (
                    <option value={regionId}>{regionId}</option>
                  )}
                  {options?.map(({ region_id, name }) => (
                    <option key={region_id} value={region_id}>
                      {name}
                    </option>
                  ))}
                </select>
              </label>
              {fields.length > 1 && (
                <Button
                  className={styles.removeRegion}
                  aria-label={`Убрать регион ${index + 1}`}
                  onClick={() =>
                    setFields((current) => current.filter((field) => field.key !== key))
                  }
                >
                  Убрать
                </Button>
              )}
            </div>
          );
        })}
        <Button
          className={styles.addRegion}
          onClick={addRegionField}
          disabled={hasEmptyField || !hasFreeRegion}
        >
          + Добавить регион
        </Button>
      </div>

      {listError && (
        <>
          <p className={styles.error} role="alert">
            {analysisRequestErrorMessage(listError)}
          </p>
          <Button onClick={retryRegionList}>Обновить список регионов</Button>
        </>
      )}
      {regionError && (
        <>
          <p className={styles.error} role="alert">
            {analysisRequestErrorMessage(regionError)}
          </p>
          <Button onClick={retryRegion}>Повторить загрузку границ</Button>
        </>
      )}
      {isLoading && <p role="status">Загружаем границы…</p>}

      <Button
        disabled={!boundaries?.length || hasEmptyField || isUploading || awaitingConfirmation}
        onClick={() => navigate(`/analysis?${regionSearchParams(regionIds)}`)}
      >
        Продолжить
      </Button>
    </div>
  );

  return (
    <>
      <AppSidebar>{sidebarContent}</AppSidebar>
      <div className={styles.MapContainer}>
        <MapView>{boundaries && <RegionBoundaries regions={boundaries} />}</MapView>

        {!regionIds.length && (
          <div className={styles.overlay}>
            <Message
              title={currentStep.title}
              description={currentStep.description}
              actions={
                <Button onClick={() => setStep(step === 0 ? 1 : 0)}>
                  {' '}
                  {step === 0 ? 'Подробнее' : 'Назад'}{' '}
                </Button>
              }
            />
          </div>
        )}
      </div>
    </>
  );
}
