package usecase

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"orchestrator-service/internal/domain"
	"slices"

	"github.com/google/uuid"
	"github.com/peterstace/simplefeatures/geom"
)

func (u *Usecase) GetAnalysisResult(ctx context.Context, jobID uuid.UUID, transports []domain.Transport) (domain.AnalysisResult, error) {
	return u.jobRepository.GetAnalysisResult(ctx, jobID, transports)
}

func (u *Usecase) CreateJob(ctx context.Context, jobID uuid.UUID, regionIDs []uuid.UUID,
	p1Latitude, p1Longitude, p2Latitude, p2Longitude float64, transportTypes []domain.Transport) (domain.JobStatus, bool, error) {
	if len(regionIDs) == 0 {
		return "", false, domain.ErrInvalidRegionIDs
	}

	regionIDs = slices.Clone(regionIDs)
	slices.SortFunc(regionIDs, func(a, b uuid.UUID) int { return bytes.Compare(a[:], b[:]) })
	inputJob := domain.Job{
		JobID:          jobID,
		RegionIDs:      slices.Compact(regionIDs),
		TransportTypes: transportTypes,
		Status:         "queued",
		Point1: domain.MapPoint{
			Latitude:  p1Latitude,
			Longitude: p1Longitude,
		},
		Point2: domain.MapPoint{
			Latitude:  p2Latitude,
			Longitude: p2Longitude,
		},
	}
	databaseJob, err := u.jobRepository.GetJob(ctx, inputJob.JobID)

	if err != nil && !errors.Is(err, domain.ErrJobNotFound) {
		return "", false, err
	}
	if err == nil {
		if !domain.EqualJobs(&inputJob, &databaseJob) {
			return "", false, domain.ErrJobConflict
		}

		u.logger.DebugContext(ctx, "returning existing analysis job",
			"job_id", jobID, "region_ids", inputJob.RegionIDs, "status", databaseJob.Status)
		return databaseJob.Status, false, nil
	}
	records, err := u.selectedRegions(ctx, inputJob.RegionIDs)
	if err != nil {
		return "", false, err
	}
	regionGeometry, err := u.loadRegionGeometry(ctx, records...)
	if err != nil {
		return "", false, err
	}
	rectangle := geom.NewEnvelope(geom.XY{
		X: p1Longitude,
		Y: p1Latitude,
	}, geom.XY{
		X: p2Longitude,
		Y: p2Latitude,
	})
	rectangleGeometry := rectangle.AsGeometry()

	isContains, err := geom.Contains(regionGeometry, rectangleGeometry)
	if err != nil {
		return "", false, fmt.Errorf("check analysis boundary: %w: %w", domain.ErrInternalServer, err)
	}
	if !isContains {
		return "", false, domain.ErrAreaOutOfBounds
	}
	err = u.jobRepository.CreateJob(ctx, &inputJob)

	if err != nil {
		switch {
		case errors.Is(err, domain.ErrJobConflict):
			dbJob, dbErr := u.jobRepository.GetJob(ctx, inputJob.JobID)
			if dbErr != nil {
				return "", false, dbErr
			}
			if !domain.EqualJobs(&inputJob, &dbJob) {
				return "", false, domain.ErrJobConflict
			}
			u.logger.DebugContext(ctx, "returning analysis job created by concurrent request",
				"job_id", jobID, "region_ids", inputJob.RegionIDs, "status", dbJob.Status)
			return dbJob.Status, false, nil
		default:
			return "", false, err
		}
	}

	u.logger.InfoContext(ctx, "analysis job queued", "job_id", jobID, "region_ids", inputJob.RegionIDs)
	return "queued", true, nil

}

func (u *Usecase) CancelJob(ctx context.Context, jobID uuid.UUID) (domain.AnalysisResult, bool, error) {

	result, err := u.jobRepository.GetAnalysisResult(ctx, jobID, []domain.Transport{})
	if err != nil {
		return domain.AnalysisResult{}, false, err
	}

	switch result.Payload.Status {
	case "failed", "completed":
		return domain.AnalysisResult{}, false, domain.ErrJobAlreadyFinished
	case "cancel_requested":
		return result, true, nil
	case "canceled":
		return result, false, nil
	}

	status, err := u.jobRepository.RequestJobCancellation(ctx, jobID)
	if err != nil {
		return domain.AnalysisResult{}, false, err
	}
	switch status {
	case "failed", "completed":
		return domain.AnalysisResult{}, false, domain.ErrJobAlreadyFinished
	}

	result.Payload.Status = status

	return result, status == "cancel_requested", nil
}
