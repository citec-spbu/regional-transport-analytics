import { API_URL } from '@/shared/config';
import type { ApiErrorBody, QueryParams } from './types';

export class ApiError extends Error {
  readonly status: number;
  readonly code: string | undefined;
  readonly regionId: string | undefined;

  constructor(status: number, message: string, code?: string, regionId?: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.regionId = regionId;
  }
}

export class RequestTimeoutError extends Error {
  constructor() {
    super('Сервер не ответил вовремя. Повторите попытку.');
    this.name = 'RequestTimeoutError';
  }
}

const REQUEST_TIMEOUT_MS = 60_000;

interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT';
  params?: QueryParams;
  body?: unknown;
  signal?: AbortSignal;
}

export function buildUrl(path: string, params: QueryParams = {}): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined) search.append(key, String(value));
  }
  const query = search.toString();
  return `${API_URL}/${path.replace(/^\/+/, '')}${query ? `?${query}` : ''}`;
}

async function toApiError(response: Response): Promise<ApiError> {
  const body: ApiErrorBody | null = await response.json().catch(() => null);
  return new ApiError(
    response.status,
    body?.message ?? `Ошибка сервера: ${response.status}`,
    body?.code,
    body?.region_id
  );
}

export async function request<T>(
  path: string,
  { method = 'GET', params, body, signal }: RequestOptions = {}
): Promise<T> {
  signal?.throwIfAborted();
  const controller = new AbortController();
  const abort = () => controller.abort(signal?.reason);
  signal?.addEventListener('abort', abort, { once: true });
  const timer = setTimeout(() => controller.abort(new RequestTimeoutError()), REQUEST_TIMEOUT_MS);

  try {
    const response = await fetch(buildUrl(path, params), {
      method,
      signal: controller.signal,
      ...(body instanceof FormData
        ? { body }
        : body !== undefined && {
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
          }),
    });
    if (!response.ok) throw await toApiError(response);
    return (await response.json()) as T;
  } catch (error) {
    controller.signal.throwIfAborted();
    throw error;
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener('abort', abort);
  }
}
