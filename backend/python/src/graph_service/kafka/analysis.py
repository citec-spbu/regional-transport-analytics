"""Blocking graph/metrics calculation. Storage and Kafka belong to the worker."""

from graph_service.application.cancellation import TaskCancelledException
from graph_service.domain.models import (
    AnalysisRequest, AnalysisStatus, TerritoryBounds, TerritorySourceType,
    FacilitySourceType, TransportMode,
)
from graph_service.kafka.schemas import KafkaEnvelope, ResultEventPayload, ErrorPayload
from graph_service.db.errors import OsmCacheStorageError
from graph_service.config import config


def failed_result(job_id, transport, code, message):
    return KafkaEnvelope.create(job_id, "RESULT", {
        "status": "failed", "graph": None, "metrics": [],
        "error": {"code": code, "message": message},
    }, transport_type=transport)


def calculate_result(service, job_id, transport, payload, token):
    """Preserve road/rail algorithms while running the complete calculation off-loop."""
    try:
        from graph_service.application.graph_serializer import GraphSerializer
        from graph_service.application.metrics_service import GraphMetricsService
        from graph_service.application.rail_metrics_service import RailMetricsService

        token.check_cancelled()
        west, south, east, north = payload.area.to_bounds()
        bbox = TerritoryBounds(min_lat=south, min_lon=west, max_lat=north, max_lon=east)
        request = AnalysisRequest(
            territory_type=TerritorySourceType.BBOX.value, bbox=bbox,
            facilities=payload.facilities or [],
            facility_source=FacilitySourceType.HYBRID.value if payload.facilities else FacilitySourceType.OSM.value,
            osm_facilities_limit=100, knn=None,
            transport_mode=TransportMode.RAIL.value if transport == "rail" else TransportMode.ROAD.value,
            output_dir=config.data_dir, save_artifacts=True, include_geojson_payload=False, refetch=False,
        )
        response = service.run_analysis(request, token)
        token.check_cancelled()
        if response.status == AnalysisStatus.ERROR.value:
            message = response.error_message or f"Ошибка построения графа {transport}"
            code = "graph_build_failed"
            if any(word in message for word in ("Overpass", "зеркал", "OSM")) or "оффлайн" in message.lower():
                code = "osm_unavailable"
            elif "валидации" in message:
                code = "invalid_parameters"
            return failed_result(job_id, transport, code, message)

        graph = response.graph_object
        if graph is None:
            alias = bbox.cache_key()
            try:
                graph = service.logistics_service.load_graphml(filename=f"{alias}_route_roads")
            except Exception:
                graph = service.logistics_service.load_graphml(filename=f"{alias}_logistics")
        facilities = ((getattr(response, "facilities", None) or graph.graph.get("facilities", []))
                      if transport == "rail" else None)
        graph_payload = GraphSerializer.serialize(graph, facilities=facilities)
        try:
            if transport == "rail":
                physical = getattr(response, "physical_graph", None) or graph.graph.get("physical_graph") or graph
                metrics = RailMetricsService.calculate_metrics(
                    graph=physical, facilities=facilities,
                    routing_graph=graph if graph.is_directed() else None,
                )
            else:
                metrics = GraphMetricsService.calculate_metrics(graph, routes=getattr(response, "routes", None))
            result = ResultEventPayload(status="completed", graph=graph_payload, metrics=metrics)
        except Exception as exc:
            result = ResultEventPayload(
                status="failed", graph=graph_payload, metrics=[],
                error=ErrorPayload(code="metrics_calculation_failed", message=f"Не удалось рассчитать метрики ({transport}): {exc}"),
            )
        token.check_cancelled()
        return KafkaEnvelope.create(job_id, "RESULT", result.to_dict(), transport_type=transport)
    except (TaskCancelledException, OsmCacheStorageError):
        raise
    except Exception as exc:
        return failed_result(job_id, transport, "internal_error", f"Внутренняя ошибка сервиса ({transport}): {exc}")
