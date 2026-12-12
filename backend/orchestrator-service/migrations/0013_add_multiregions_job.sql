-- +goose Up
ALTER TABLE jobs DROP CONSTRAINT jobs_region_id_fkey;
ALTER TABLE jobs RENAME COLUMN region_id TO region_ids;
ALTER TABLE jobs ALTER COLUMN region_ids TYPE UUID[] USING ARRAY[region_ids];
ALTER TABLE jobs ADD CONSTRAINT jobs_regions_not_empty CHECK (cardinality(region_ids) > 0);

-- +goose Down
ALTER TABLE jobs ADD CONSTRAINT jobs_single_region CHECK (cardinality(region_ids) = 1);
ALTER TABLE jobs DROP CONSTRAINT jobs_single_region, DROP CONSTRAINT jobs_regions_not_empty;
ALTER TABLE jobs ALTER COLUMN region_ids TYPE UUID USING region_ids[1];
ALTER TABLE jobs RENAME COLUMN region_ids TO region_id;
ALTER TABLE jobs ADD FOREIGN KEY (region_id) REFERENCES regions(id) ON DELETE CASCADE;
