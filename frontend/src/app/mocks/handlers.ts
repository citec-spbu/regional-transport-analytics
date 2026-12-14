import { http, HttpResponse, delay } from 'msw';
import {
  GRAPH_TRANSPORT_MODES,
  getNodeTransport,
  type AnalysisResult,
  type AnalysisStatus,
  type AnalysisTransport,
  type AnalysisWorkingStatus,
  type AnalysisWorkResult,
  type Graph,
  type Metric,
} from '@/entities/analysis';
import type { Region, RegionFeatureCollection, RegionSummary } from '@/entities/region';
import type { Position } from '@/shared/api';
import { API_URL } from '@/shared/config';
import { buildRailGraph } from './railGraph';

interface MapPoint {
  latitude: number;
  longitude: number;
}

interface AnalysisBody {
  region_ids: string[];
  area: { first_point: MapPoint; second_point: MapPoint };
  transports: AnalysisTransport[];
}

interface MockJob {
  scenario: string;
  resultAttempts?: number;
  heartbeatOutageStartedAt?: number;
  cancelRequestFailed?: boolean;
  completedDuringCancel?: boolean;
  params: string;
  transports: AnalysisTransport[];
  createdAt: number;
  lastSeenAt: number;
  canceled: boolean;
  cancellationRequestedAt?: number;
  heartbeatTimedOut?: boolean;
  graph: Graph;
}

interface MockRegion extends RegionSummary {
  boundary?: Region['boundary'];
  bounds: [minLng: number, minLat: number, maxLng: number, maxLat: number];
}

const REGIONS: MockRegion[] = [
  {
    region_id: '12516e64-3ea1-4228-a22d-47f4b6384920',
    name: 'spb.geojson',
    bounds: [29.4, 59.6, 30.8, 60.25],
  },
  {
    region_id: '2d85238b-eb8c-42ad-a7ff-6dfcc5207f19',
    name: 'leningrad-region.geojson',
    bounds: [30.8, 59.6, 35.7, 61.3],
  },
  {
    region_id: 'b6fae499-5b13-4033-8ef1-d55537da69e5',
    name: 'pskov-region.geojson',
    bounds: [27.7, 58.4, 30.8, 59.3],
  },
];

const UUID = /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i;

function parseRegionIds(value: unknown): string[] | null {
  if (
    !Array.isArray(value) ||
    !value.length ||
    !value.every((id): id is string => typeof id === 'string' && UUID.test(id))
  ) {
    return null;
  }
  return [...new Set(value.map((id) => id.toLowerCase()))];
}

function findRegions(regionIds: string[]): MockRegion[] | null {
  const regions: MockRegion[] = [];
  for (const id of regionIds) {
    const region = REGIONS.find(({ region_id }) => region_id === id);
    if (!region) return null;
    regions.push(region);
  }
  return regions;
}

function readJobParams(job: MockJob): AnalysisBody {
  const params = JSON.parse(job.params) as AnalysisBody & { region_id?: string };
  const legacyRegions = { 'region-001': REGIONS[0].region_id, 'region-002': REGIONS[1].region_id };
  const legacyId = legacyRegions[params.region_id as keyof typeof legacyRegions];
  return {
    region_ids: params.region_ids ?? (legacyId ? [legacyId] : []),
    area: params.area,
    transports: params.transports,
  };
}

function regionOf({
  region_id,
  boundary,
  bounds: [minLng, minLat, maxLng, maxLat],
}: MockRegion): Region {
  if (boundary) return { region_id, boundary };
  const ring: Position[] = [
    [minLng, minLat],
    [maxLng, minLat],
    [maxLng, maxLat],
    [minLng, maxLat],
    [minLng, minLat],
  ];
  return { region_id, boundary: { type: 'Polygon', coordinates: [ring] } };
}

function isInside({ bounds: [minLng, minLat, maxLng, maxLat] }: MockRegion, point: MapPoint) {
  return (
    point.longitude >= minLng &&
    point.longitude <= maxLng &&
    point.latitude >= minLat &&
    point.latitude <= maxLat
  );
}

function axisMidpoints(start: number, end: number, regionEdges: number[]): number[] {
  const min = Math.min(start, end);
  const max = Math.max(start, end);
  const cuts = [
    min,
    ...regionEdges.filter((edge) => edge > min && edge < max).sort((a, b) => a - b),
    max,
  ];
  return cuts.slice(1).map((edge, index) => (edge + cuts[index]) / 2);
}

function coversArea(regions: MockRegion[], { first_point, second_point }: AnalysisBody['area']) {
  const longitudes = axisMidpoints(
    first_point.longitude,
    second_point.longitude,
    regions.flatMap(({ bounds }) => [bounds[0], bounds[2]])
  );
  const latitudes = axisMidpoints(
    first_point.latitude,
    second_point.latitude,
    regions.flatMap(({ bounds }) => [bounds[1], bounds[3]])
  );
  return longitudes.every((longitude) =>
    latitudes.every((latitude) =>
      regions.some((region) => isInside(region, { longitude, latitude }))
    )
  );
}

const STORAGE_KEY = 'mock-analysis-jobs';
const QUEUE_MS = 1000;
const GRAPH_MS = 3000;
const METRICS_MS = 25000;
const RAIL_DELAY_MS = 5000;
const HEARTBEAT_TIMEOUT_MS = 10000;
const HEARTBEAT_RESPONSE_OUTAGE_MS = 12_500;
const CANCEL_CONFIRMATION_MS = 5000;
const RETRY_FAILURE_COUNT = 3;
const NODES_COUNT = 15;

const loadJobs = (): Record<string, MockJob> =>
  JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '{}');
const saveJobs = (jobs: Record<string, MockJob>) =>
  localStorage.setItem(STORAGE_KEY, JSON.stringify(jobs));

const error = (status: number, code: string, message: string) =>
  HttpResponse.json({ code, message }, { status });

function buildRoadGraph({ first_point, second_point }: AnalysisBody['area']): Graph {
  const nodes: Graph['nodes'] = Array.from({ length: NODES_COUNT }, (_, i) => ({
    id: String(i),
    position: [
      first_point.longitude +
        (second_point.longitude - first_point.longitude) * (0.1 + (i % 5) * 0.2),
      first_point.latitude +
        (second_point.latitude - first_point.latitude) * (0.1 + Math.floor(i / 5) * 0.35),
    ] as [number, number],
    attributes: {
      transport_mode: 'road',
      is_isolated: i === NODES_COUNT - 1,
      name: `Node ${i}`,
      degree: 0,
      object_type:
        i === 0 || i === NODES_COUNT - 1 ? 'warehouse' : i % 3 === 0 ? 'intersection' : 'road_node',
    },
  }));
  const edges: Graph['edges'] = nodes.slice(1, -1).flatMap((node, i) => [
    {
      id: String(i),
      source: String(i),
      target: node.id,
      segment_id: i === 0 ? undefined : `segment-${i}`,
      geometry: [nodes[i].position, node.position],
      attributes: {
        transport_mode: 'road',
        edge_type: i === 0 ? 'access_connector' : 'road',
        oneway: false,
      },
    },
    {
      id: `reverse-${i}`,
      source: node.id,
      target: String(i),
      segment_id: i === 0 ? undefined : `segment-${i}`,
      geometry: [node.position, nodes[i].position],
      attributes: {
        transport_mode: 'road',
        edge_type: i === 0 ? 'access_connector' : 'road',
        oneway: false,
      },
    },
  ]);

  return { nodes, edges };
}

function buildGraph({ area, transports }: AnalysisBody): Graph {
  const graph: Graph = { nodes: [], edges: [] };
  if (transports.includes('road')) {
    const road = buildRoadGraph(area);
    graph.nodes.push(...road.nodes);
    graph.edges.push(...road.edges);
  }
  if (transports.includes('rail')) {
    const { first_point, second_point } = area;
    const rail = buildRailGraph(
      [first_point.longitude, first_point.latitude],
      [second_point.longitude, second_point.latitude]
    );
    graph.nodes.push(...rail.nodes);
    graph.edges.push(...rail.edges);
  }
  return graph;
}

function metricsOf(graph: Graph, transport: string): Metric[] {
  if (transport === 'rail') {
    const switches = graph.nodes.filter((node) => node.attributes?.node_kind === 'switch');
    const stations = graph.nodes.filter((node) => node.attributes?.object_type === 'rail_facility');
    return [
      { name: 'station_count', value: stations.length },
      { name: 'switch_count', value: switches.length },
      ...switches.map(({ id }, index) => ({
        node_id: id,
        name: 'betweenness_centrality',
        value: (index + 1) / (switches.length + 1),
      })),
    ];
  }

  const warehouses = graph.nodes.filter((node) => node.attributes?.object_type === 'warehouse');
  const intersections = graph.nodes.filter(
    (node) => node.attributes?.object_type === 'intersection'
  );
  const roadSegments = new Set(graph.edges.flatMap((edge) => edge.segment_id ?? []));
  const rank = 1 / graph.nodes.length;
  return [
    ...graph.nodes.map((node) => ({ node_id: node.id, name: 'pagerank', value: rank })),
    { name: 'warehouse_count', value: warehouses.length },
    { name: 'intersection_count', value: intersections.length },
    { name: 'road_segment_count', value: roadSegments.size },
  ];
}

function transportDelay(transport: string): number {
  return transport === 'rail' ? RAIL_DELAY_MS : 0;
}

function statusOf(jobId: string, job: MockJob, now = Date.now()): AnalysisStatus {
  const elapsed = now - job.createdAt;
  const cancelAt =
    job.cancellationRequestedAt ??
    (job.scenario === 'canceled' && elapsed >= METRICS_MS ? job.createdAt + METRICS_MS : undefined);
  const workElapsed = cancelAt === undefined ? elapsed : cancelAt - job.createdAt;
  const graphFailed = job.scenario === 'graph-failed';
  const working_statuses = job.transports.map((transport_type): AnalysisWorkingStatus => {
    const duration = workElapsed - transportDelay(transport_type);
    const graph_available = !graphFailed && (!!job.completedDuringCancel || duration >= GRAPH_MS);
    const metricsFinished = !!job.completedDuringCancel || duration >= METRICS_MS;
    const metricsFailed = job.scenario === 'failed' && metricsFinished;
    return {
      transport_type,
      graph_available,
      metrics_available:
        graph_available &&
        metricsFinished &&
        !metricsFailed &&
        job.scenario !== 'canceled' &&
        !job.canceled,
      error: graphFailed
        ? { code: 'graph_build_failed', message: 'Не удалось построить граф.' }
        : metricsFailed
          ? { code: 'metrics_calculation_failed', message: 'Не удалось рассчитать метрики.' }
          : undefined,
    };
  });
  const base = { job_id: jobId, working_statuses };

  if (graphFailed) return { ...base, status: 'failed' };
  if (cancelAt !== undefined) {
    return {
      ...base,
      status: now - cancelAt >= CANCEL_CONFIRMATION_MS ? 'canceled' : 'cancel_requested',
    };
  }
  if (job.canceled) return { ...base, status: 'canceled' };
  if (
    job.completedDuringCancel ||
    job.transports.every((mode) => elapsed >= METRICS_MS + transportDelay(mode))
  ) {
    return { ...base, status: 'completed' };
  }
  return { ...base, status: elapsed < QUEUE_MS ? 'queued' : 'running' };
}

function findJob(request: Request) {
  const { searchParams } = new URL(request.url);
  const jobId = searchParams.get('job_id') ?? '';
  const jobs = loadJobs();
  const job = jobs[jobId];
  const now = Date.now();
  if (job) {
    const deadline = job.lastSeenAt + HEARTBEAT_TIMEOUT_MS;
    if (now > deadline) {
      const { status } = statusOf(jobId, job, deadline);
      if (status === 'queued' || status === 'running') {
        job.cancellationRequestedAt = deadline;
        job.heartbeatTimedOut = true;
        saveJobs(jobs);
      }
    }
  }
  return { jobId, jobs, job, now, searchParams };
}

async function saveRegion(request: Request, id?: string) {
  const file = (await request.formData()).get('file');
  if (!(file instanceof File)) return error(400, 'missing_file', 'Выберите файл.');
  const existing = REGIONS.find((region) =>
    id ? region.region_id === id : region.name === file.name
  );
  if (id && !existing) return error(404, 'region_not_found', 'Регион не найден.');
  if (!id && existing) {
    return HttpResponse.json(
      {
        code: 'region_already_exists',
        region_id: existing.region_id,
        field: 'file',
        message: 'Регион с таким именем уже существует.',
      },
      { status: 409 }
    );
  }

  try {
    const collection: RegionFeatureCollection = JSON.parse(await file.text());
    const polygons = collection.features.flatMap(({ geometry }) =>
      geometry.type === 'Polygon' ? [geometry.coordinates] : geometry.coordinates
    );
    const bounds: MockRegion['bounds'] = [Infinity, Infinity, -Infinity, -Infinity];
    for (const [lng, lat] of polygons.flat(2)) {
      bounds[0] = Math.min(bounds[0], lng);
      bounds[1] = Math.min(bounds[1], lat);
      bounds[2] = Math.max(bounds[2], lng);
      bounds[3] = Math.max(bounds[3], lat);
    }
    if (!bounds.every(Number.isFinite))
      return error(422, 'invalid_region_file', 'Некорректные границы.');
    const region: MockRegion = {
      region_id: existing?.region_id ?? crypto.randomUUID(),
      name: existing?.name ?? file.name,
      bounds,
      boundary:
        polygons.length === 1
          ? { type: 'Polygon', coordinates: polygons[0] }
          : { type: 'MultiPolygon', coordinates: polygons },
    };
    if (existing) Object.assign(existing, region);
    else REGIONS.push(region);
    return HttpResponse.json(regionOf(region), { status: existing ? 200 : 201 });
  } catch {
    return error(422, 'invalid_region_file', 'Некорректный GeoJSON.');
  }
}

export const handlers = [
  http.post(`${API_URL}/regions`, ({ request }) => saveRegion(request)),
  http.put(`${API_URL}/regions/:regionId`, ({ request, params }) =>
    saveRegion(request, String(params.regionId))
  ),

  http.get(`${API_URL}/regions`, () =>
    HttpResponse.json(REGIONS.map(({ region_id, name }) => ({ region_id, name })))
  ),

  http.get(`${API_URL}/regions/:regionIds`, ({ params }) => {
    const regionIds = parseRegionIds(String(params.regionIds).split(','));
    if (!regionIds) return error(400, 'invalid_region_ids', 'Укажите один или несколько UUID.');
    const regions = findRegions(regionIds);
    if (!regions) return error(404, 'region_not_found', 'Один из регионов не найден.');
    return HttpResponse.json(regions.map(regionOf));
  }),

  http.post(`${API_URL}/analysis`, async ({ request }) => {
    const jobId = new URL(request.url).searchParams.get('job_id');
    if (!jobId) return error(400, 'missing_job_id', 'Не передан job_id.');

    const body = (await request.json()) as AnalysisBody;
    const regionIds = parseRegionIds(body.region_ids);
    if (!regionIds) return error(422, 'invalid_region_ids', 'Укажите один или несколько UUID.');
    if (!body.transports.length) return error(422, 'validation_error', 'Не выбран вид транспорта.');
    if (
      body.transports.some((mode) => !GRAPH_TRANSPORT_MODES.some((supported) => supported === mode))
    ) {
      return error(
        422,
        'invalid_transports',
        'Выберите автомобильный или железнодорожный транспорт.'
      );
    }
    const jobs = loadJobs();
    const params = JSON.stringify({
      region_ids: regionIds.sort(),
      area: body.area,
      transports: body.transports,
    });
    const existing = jobs[jobId];
    if (existing) {
      if (JSON.stringify(readJobParams(existing)) !== params) {
        return error(409, 'job_parameters_conflict', 'Этот job_id уже используется.');
      }
      return HttpResponse.json({ job_id: jobId, status: statusOf(jobId, existing).status });
    }

    const regions = findRegions(regionIds);
    if (!regions) return error(404, 'region_not_found', 'Один из регионов не найден.');
    if (!coversArea(regions, body.area)) {
      return error(422, 'area_outside_region', 'Область выходит за границы выбранных регионов.');
    }

    const now = Date.now();
    jobs[jobId] = {
      scenario: import.meta.env.VITE_ANALYSIS_MOCK_SCENARIO ?? 'completed',
      params,
      transports: body.transports,
      createdAt: now,
      lastSeenAt: now,
      canceled: false,
      graph: buildGraph(body),
    };
    saveJobs(jobs);
    return HttpResponse.json({ job_id: jobId, status: 'queued' }, { status: 202 });
  }),

  http.post(`${API_URL}/analysis/heartbeat`, async ({ request }) => {
    const { jobId, jobs, job, now } = findJob(request);
    if (!jobId) return error(400, 'missing_job_id', 'Не передан job_id.');
    if (!job) return error(404, 'job_not_found', 'Задача не найдена.');

    const outageStartedAt = job.heartbeatOutageStartedAt ?? now;
    const dropResponse =
      job.scenario === 'heartbeat-network-error' &&
      now - outageStartedAt < HEARTBEAT_RESPONSE_OUTAGE_MS;
    if (dropResponse) job.heartbeatOutageStartedAt = outageStartedAt;
    if (!job.heartbeatTimedOut) job.lastSeenAt = now;
    saveJobs(jobs);
    if (dropResponse) return HttpResponse.error();

    const snapshot = statusOf(jobId, job, now);
    if (job.heartbeatTimedOut) {
      snapshot.error = {
        code: 'heartbeat_timeout_exceeded',
        message: 'Heartbeat не поступал более 10 секунд. Срок подтверждения активности истёк.',
      };
    }
    if (job.scenario === 'slow-heartbeat') await delay(12000);
    return HttpResponse.json(snapshot);
  }),

  http.post(`${API_URL}/analysis/cancel`, ({ request }) => {
    const { jobId, job, jobs, now } = findJob(request);
    if (!jobId) return error(400, 'missing_job_id', 'Не передан job_id.');
    if (!job) return error(404, 'job_not_found', 'Задача не найдена.');

    const snapshot = statusOf(jobId, job, now);
    if (snapshot.status === 'completed' || snapshot.status === 'failed') {
      return error(409, 'job_already_finished', 'Задача уже завершена.');
    }
    if (snapshot.status === 'canceled') return HttpResponse.json(snapshot);
    if (snapshot.status === 'cancel_requested') return HttpResponse.json(snapshot, { status: 202 });

    if (job.scenario === 'cancel-race') {
      job.completedDuringCancel = true;
      saveJobs(jobs);
      return error(409, 'job_already_finished', 'Задача уже завершена.');
    }
    if (job.scenario === 'cancel-network-error' && !job.cancelRequestFailed) {
      job.cancelRequestFailed = true;
      saveJobs(jobs);
      return HttpResponse.error();
    }

    job.cancellationRequestedAt = now;
    saveJobs(jobs);
    return HttpResponse.json(statusOf(jobId, job, now), { status: 202 });
  }),

  http.get(`${API_URL}/analysis/result`, async ({ request }) => {
    const { jobId, job, jobs, now, searchParams } = findJob(request);
    if (!jobId) return error(400, 'missing_job_id', 'Не передан job_id.');
    for (const field of ['is_road', 'is_rail']) {
      const value = searchParams.get(field);
      if (value !== null && value !== 'true' && value !== 'false') {
        return HttpResponse.json(
          { code: 'invalid_boolean', field, message: 'Ожидается true или false' },
          { status: 400 }
        );
      }
    }
    if (!job) return error(404, 'job_not_found', 'Задача не найдена.');

    const status = statusOf(jobId, job, now);
    const failuresBeforeRecovery =
      job.scenario === 'result-unavailable'
        ? RETRY_FAILURE_COUNT
        : job.scenario === 'retry-final-result'
          ? 1
          : 0;
    if (status.status === 'completed' && (job.resultAttempts ?? 0) < failuresBeforeRecovery) {
      job.resultAttempts = (job.resultAttempts ?? 0) + 1;
      saveJobs(jobs);
      return error(
        job.scenario === 'result-unavailable' ? 503 : 500,
        'temporary_error',
        'Результат временно недоступен.'
      );
    }
    const works =
      status.working_statuses?.map((work): AnalysisWorkResult => {
        const mode = work.transport_type;
        const include =
          (mode === 'road' && searchParams.get('is_road') === 'true') ||
          (mode === 'rail' && searchParams.get('is_rail') === 'true');
        const graph =
          include && job.scenario !== 'empty-graph'
            ? {
                nodes: job.graph.nodes.filter((node) => getNodeTransport(node) === mode),
                edges: job.graph.edges.filter(
                  (edge) => (edge.attributes?.transport_mode ?? 'road') === mode
                ),
              }
            : { nodes: [], edges: [] };
        return {
          transport_type: work.transport_type,
          graph: include && work.graph_available ? graph : null,
          metrics:
            include &&
            work.metrics_available &&
            job.scenario !== 'empty-metrics' &&
            graph.nodes.length
              ? metricsOf(graph, mode)
              : [],
        };
      }) ?? [];
    const single = works.length === 1 ? works[0] : undefined;
    const result: AnalysisResult = {
      ...status,
      region_ids: readJobParams(job).region_ids,
      graph: single?.graph ?? null,
      metrics: single?.metrics ?? [],
      work_results: works.length > 1 ? works : undefined,
    };
    if (job.scenario === 'slow-result') await delay(12000);
    return HttpResponse.json(result);
  }),
];
