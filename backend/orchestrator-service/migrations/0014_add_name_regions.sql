-- +goose Up
ALTER TABLE regions ADD COLUMN name VARCHAR(64) NOT NULL UNIQUE;

-- +goose Down
ALTER TABLE regions DROP COLUMN name;
