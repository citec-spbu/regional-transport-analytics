package postgres

import (
	"context"
	"errors"
	"fmt"
	"orchestrator-service/internal/domain"
	"strings"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
)

func (p *DB) GetRegionInfo(ctx context.Context, regionID uuid.UUID) (domain.ObjectKey, error) {

	var objectKey domain.ObjectKey

	err := p.pool.QueryRow(ctx, `SELECT object_key FROM regions WHERE id = $1`, regionID).Scan(&objectKey)

	if err != nil {
		switch {
		case errors.Is(err, pgx.ErrNoRows):
			return "", domain.ErrRegionNotFound
		default:
			return "", fmt.Errorf("get region: %w: %w", domain.ErrInternalDB, err)
		}
	}
	return objectKey, nil
}

func (p *DB) GetRegionKeys(ctx context.Context, ids []uuid.UUID) (map[uuid.UUID]domain.ObjectKey, error) {
	rows, err := p.pool.Query(ctx, `SELECT id, object_key FROM regions WHERE id = ANY($1::uuid[])`, ids)
	if err != nil {
		return nil, fmt.Errorf("get region keys: %w: %w", domain.ErrInternalDB, err)
	}
	keys := make(map[uuid.UUID]domain.ObjectKey, len(ids))
	var id uuid.UUID
	var key domain.ObjectKey
	_, err = pgx.ForEachRow(rows, []any{&id, &key}, func() error {
		keys[id] = key
		return nil
	})
	if err != nil {
		return nil, fmt.Errorf("read region keys: %w: %w", domain.ErrInternalDB, err)
	}
	return keys, nil
}

func (p *DB) GetRegionIDByName(ctx context.Context, name string) (uuid.UUID, error) {
	var id uuid.UUID
	err := p.pool.QueryRow(ctx, `SELECT id FROM regions WHERE name = $1`, name).Scan(&id)
	if errors.Is(err, pgx.ErrNoRows) {
		return uuid.Nil, domain.ErrRegionNotFound
	}
	if err != nil {
		return uuid.Nil, fmt.Errorf("get region by name: %w: %w", domain.ErrInternalDB, err)
	}
	return id, nil
}

func (p *DB) CreateRegionInfo(ctx context.Context, key domain.ObjectKey, name string, regionID uuid.UUID) error {
	tag, err := p.pool.Exec(ctx, `INSERT INTO regions (id, name, object_key) VALUES ($1,$2,$3)
		ON CONFLICT (name) DO NOTHING`, regionID, name, key)
	if err != nil {
		return regionWriteError(err)
	}
	if tag.RowsAffected() == 0 {
		return domain.ErrRegionAlreadyExists
	}
	return nil
}

func (p *DB) UpdateRegionKey(ctx context.Context, id uuid.UUID, oldKey, newKey domain.ObjectKey) error {
	tag, err := p.pool.Exec(ctx, `UPDATE regions SET object_key = $3 WHERE id = $1 AND object_key = $2`, id, oldKey, newKey)
	if err != nil {
		return regionWriteError(err)
	}
	if tag.RowsAffected() == 0 {
		return domain.ErrRegionConflict
	}
	return nil
}

func regionWriteError(err error) error {
	var pgErr *pgconn.PgError
	if pgconn.SafeToRetry(err) || (errors.As(err, &pgErr) &&
		(strings.HasPrefix(pgErr.Code, "23") || pgErr.Code == "40001" || pgErr.Code == "40P01")) {
		return fmt.Errorf("write region: %w: %w: %w", domain.ErrInternalDB, domain.ErrRegionWriteRejected, err)
	}
	return fmt.Errorf("write region: %w: %w", domain.ErrInternalDB, err)
}

func (p *DB) GetRegionsInfo(ctx context.Context) ([]domain.RegionInfo, error) {
	rows, err := p.pool.Query(ctx, `SELECT id, name FROM regions ORDER BY created_at, id`)
	if err != nil {
		return nil, fmt.Errorf("get regions: %w: %w", domain.ErrInternalDB, err)
	}
	defer rows.Close()

	regions := make([]domain.RegionInfo, 0)
	for rows.Next() {
		var region domain.RegionInfo
		if err := rows.Scan(&region.ID, &region.Name); err != nil {
			return nil, fmt.Errorf("scan region: %w: %w", domain.ErrInternalDB, err)
		}
		regions = append(regions, region)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("read regions: %w: %w", domain.ErrInternalDB, err)
	}
	return regions, nil
}
