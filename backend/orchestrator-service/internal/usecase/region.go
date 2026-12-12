package usecase

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"orchestrator-service/internal/domain"
	"orchestrator-service/internal/dto"
	"path"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/google/uuid"
	"github.com/peterstace/simplefeatures/geom"
)

func (u *Usecase) AddRegion(ctx context.Context, name, filePath string, collection dto.RegionFeatureCollection) (domain.Region, error) {
	name = path.Base(strings.ReplaceAll(strings.TrimSpace(name), "\\", "/"))
	if name == "." || name == ".." || name == "/" || strings.ContainsRune(name, 0) ||
		!utf8.ValidString(name) || utf8.RuneCountInString(name) > 64 {
		return domain.Region{}, domain.ErrInvalidRegionName
	}
	id, err := u.regionRepository.GetRegionIDByName(ctx, name)
	if err == nil {
		return domain.Region{ID: id}, domain.ErrRegionAlreadyExists
	}
	if !errors.Is(err, domain.ErrRegionNotFound) {
		return domain.Region{}, err
	}
	boundary, err := buildRegionBoundary(ctx, collection)
	if err != nil {
		return domain.Region{}, err
	}
	id = uuid.New()
	objectKey := domain.ObjectKey(id.String() + "/" + name)
	if err := u.minIO.FPutObject(ctx, objectKey, filePath); err != nil {
		return domain.Region{}, err
	}
	writeErr := u.regionRepository.CreateRegionInfo(ctx, objectKey, name, id)
	if errors.Is(writeErr, domain.ErrRegionAlreadyExists) {
		u.removeRegionObject(ctx, id, objectKey)
		existingID, lookupErr := u.regionRepository.GetRegionIDByName(ctx, name)
		if lookupErr != nil {
			return domain.Region{}, lookupErr
		}
		return domain.Region{ID: existingID}, writeErr
	}
	if err := u.confirmRegionWrite(ctx, id, objectKey, writeErr); err != nil {
		return domain.Region{}, err
	}
	return domain.Region{ID: id, Boundary: boundary}, nil
}

func (u *Usecase) UpdateRegion(ctx context.Context, id uuid.UUID, filePath string, collection dto.RegionFeatureCollection) (domain.Region, error) {
	oldKey, err := u.regionRepository.GetRegionInfo(ctx, id)
	if err != nil {
		return domain.Region{}, err
	}
	boundary, err := buildRegionBoundary(ctx, collection)
	if err != nil {
		return domain.Region{}, err
	}
	newKey := domain.ObjectKey(id.String() + "/" + uuid.NewString() + ".geojson")
	if err := u.minIO.FPutObject(ctx, newKey, filePath); err != nil {
		return domain.Region{}, err
	}
	writeErr := u.regionRepository.UpdateRegionKey(ctx, id, oldKey, newKey)
	if err := u.confirmRegionWrite(ctx, id, newKey, writeErr); err != nil {
		return domain.Region{}, err
	}
	u.removeRegionObject(ctx, id, oldKey)
	return domain.Region{ID: id, Boundary: boundary}, nil
}

func (u *Usecase) removeRegionObject(ctx context.Context, id uuid.UUID, key domain.ObjectKey) {
	cleanupCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 3*time.Second)
	defer cancel()
	if err := u.minIO.RemoveObject(cleanupCtx, key); err != nil {
		u.logger.ErrorContext(cleanupCtx, "failed to remove unused region object",
			"region_id", id, "object_key", key, "error", err)
	}
}

func (u *Usecase) confirmRegionWrite(ctx context.Context, regionID uuid.UUID, objectKey domain.ObjectKey, writeErr error) error {
	if writeErr == nil {
		return nil
	}
	if errors.Is(writeErr, domain.ErrRegionConflict) || errors.Is(writeErr, domain.ErrRegionWriteRejected) {
		u.removeRegionObject(ctx, regionID, objectKey)
		return writeErr
	}
	// После потери соединения запись могла уже зафиксироваться.
	recoveryCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 3*time.Second)
	defer cancel()
	storedKey, checkErr := u.regionRepository.GetRegionInfo(recoveryCtx, regionID)
	if checkErr == nil && storedKey == objectKey {
		return nil
	}
	u.logger.ErrorContext(recoveryCtx, "region write not confirmed; uploaded object retained",
		"region_id", regionID, "object_key", objectKey, "error", writeErr, "check_error", checkErr)
	return writeErr
}

func buildRegionBoundary(ctx context.Context, featureCollection dto.RegionFeatureCollection) (domain.BoundaryGeometry, error) {
	if featureCollection.Type != "FeatureCollection" || len(featureCollection.Features) == 0 {
		return domain.BoundaryGeometry{}, domain.ErrInvalidRegionFile
	}
	var coordinates [][][][]float64
	geometries := make([]dto.BoundaryGeometry, 0, len(featureCollection.Features))
	for _, feature := range featureCollection.Features {
		if err := ctx.Err(); err != nil {
			return domain.BoundaryGeometry{}, err
		}
		if feature.Type != "Feature" || len(feature.Properties) == 0 ||
			bytes.Contains(feature.Geometry.Coordinates, []byte("null")) {
			return domain.BoundaryGeometry{}, domain.ErrInvalidRegionFile
		}
		var properties map[string]any
		if err := json.Unmarshal(feature.Properties, &properties); err != nil {
			return domain.BoundaryGeometry{}, fmt.Errorf("decode feature properties: %w: %w", domain.ErrInvalidRegionFile, err)
		}
		switch feature.Geometry.Type {
		case "Polygon":
			var polygon [][][]float64
			if err := json.Unmarshal(feature.Geometry.Coordinates, &polygon); err != nil {
				return domain.BoundaryGeometry{}, fmt.Errorf("decode region coordinates: %w: %w", domain.ErrInvalidRegionFile, err)
			}
			coordinates = append(coordinates[:0], polygon)
		case "MultiPolygon":
			if err := json.Unmarshal(feature.Geometry.Coordinates, &coordinates); err != nil {
				return domain.BoundaryGeometry{}, fmt.Errorf("decode region coordinates: %w: %w", domain.ErrInvalidRegionFile, err)
			}
		default:
			return domain.BoundaryGeometry{}, domain.ErrInvalidRegionFile
		}
		if len(coordinates) == 0 {
			return domain.BoundaryGeometry{}, domain.ErrInvalidRegionFile
		}
		for _, polygon := range coordinates {
			if err := CheckPolygons(polygon); err != nil {
				return domain.BoundaryGeometry{}, err
			}
		}
		geometries = append(geometries, feature.Geometry)
	}

	geometry, err := mergeRegionGeometries(geometries)
	if err != nil {
		return domain.BoundaryGeometry{}, fmt.Errorf("merge uploaded region: %w: %w", domain.ErrInvalidRegionFile, err)
	}
	return boundaryFromGeometry(geometry)
}

func boundaryFromGeometry(geometry geom.Geometry) (domain.BoundaryGeometry, error) {
	geometryJSON, err := geometry.MarshalJSON()
	if err != nil {
		return domain.BoundaryGeometry{}, fmt.Errorf("encode region boundary: %w: %w", domain.ErrInternalServer, err)
	}

	var boundary dto.BoundaryGeometry
	if err := json.Unmarshal(geometryJSON, &boundary); err != nil {
		return domain.BoundaryGeometry{}, fmt.Errorf("decode region boundary: %w: %w", domain.ErrInternalServer, err)
	}
	return domain.BoundaryGeometry{Type: boundary.Type, Coordinates: boundary.Coordinates}, nil
}

func mergeRegionGeometries(boundaries []dto.BoundaryGeometry) (geom.Geometry, error) {
	if len(boundaries) == 0 {
		return geom.Geometry{}, domain.ErrInvalidRegionFile
	}
	geometries := make([]geom.Geometry, 0, len(boundaries))
	for _, boundary := range boundaries {
		if boundary.Type != "Polygon" && boundary.Type != "MultiPolygon" {
			return geom.Geometry{}, domain.ErrInvalidRegionFile
		}
		data, err := json.Marshal(boundary)
		if err != nil {
			return geom.Geometry{}, err
		}
		geometry, err := geom.UnmarshalGeoJSON(data)
		if err != nil {
			return geom.Geometry{}, err
		}
		if geometry.IsEmpty() {
			return geom.Geometry{}, domain.ErrInvalidRegionFile
		}
		geometries = append(geometries, geometry)
	}
	if len(geometries) == 1 {
		return geometries[0], nil
	}
	return geom.UnionMany(geometries)
}

func CheckPolygons(polygon [][][]float64) error {
	if len(polygon) == 0 {
		return domain.ErrInvalidRegionFile
	}

	for _, contur := range polygon {
		if len(contur) < 4 {
			return domain.ErrInvalidRegionFile
		}

		for _, point := range contur {
			if len(point) != 2 {
				return domain.ErrInvalidRegionFile
			}
			if !(point[1] >= -90 && point[1] <= 90 &&
				point[0] >= -180 && point[0] <= 180) {
				return domain.ErrInvalidRegionFile
			}
		}
		first, last := contur[0], contur[len(contur)-1]
		if first[0] != last[0] || first[1] != last[1] {
			return domain.ErrInvalidRegionFile
		}

	}

	return nil

}

func (u *Usecase) GetRegions(ctx context.Context) ([]domain.RegionInfo, error) {
	return u.regionRepository.GetRegionsInfo(ctx)
}

func (u *Usecase) selectedRegions(ctx context.Context, ids []uuid.UUID) ([]domain.RegionRecord, error) {
	if len(ids) == 0 {
		return nil, domain.ErrInvalidRegionIDs
	}
	keys, err := u.regionRepository.GetRegionKeys(ctx, ids)
	if err != nil {
		return nil, err
	}
	records := make([]domain.RegionRecord, 0, len(keys))
	for _, id := range ids {
		key, ok := keys[id]
		if !ok {
			return nil, domain.ErrRegionNotFound
		}
		records = append(records, domain.RegionRecord{ID: id, ObjectKey: key})
	}
	return records, nil
}

func (u *Usecase) loadRegionGeometry(ctx context.Context, records ...domain.RegionRecord) (geom.Geometry, error) {
	boundaries := make([]dto.BoundaryGeometry, 0, len(records))
	for _, record := range records {
		region, err := u.minIO.GetObject(ctx, record.ObjectKey)
		if err != nil {
			return geom.Geometry{}, err
		}
		for _, feature := range region.Features {
			boundaries = append(boundaries, feature.Geometry)
		}
	}
	geometry, err := mergeRegionGeometries(boundaries)
	if err != nil {
		return geom.Geometry{}, fmt.Errorf("parse stored region geometry: %w: %v", domain.ErrInvalidRegionData, err)
	}
	return geometry, nil
}

func (u *Usecase) GetRegionBoundaries(ctx context.Context, ids []uuid.UUID) ([]domain.Region, error) {
	records, err := u.selectedRegions(ctx, ids)
	if err != nil {
		return nil, err
	}
	regions := make([]domain.Region, 0, len(records))
	seen := make(map[uuid.UUID]bool, len(records))
	for _, record := range records {
		if seen[record.ID] {
			continue
		}
		seen[record.ID] = true
		geometry, err := u.loadRegionGeometry(ctx, record)
		if err != nil {
			return nil, err
		}
		boundary, err := boundaryFromGeometry(geometry)
		if err != nil {
			return nil, err
		}
		regions = append(regions, domain.Region{ID: record.ID, Boundary: boundary})
	}
	return regions, nil
}
