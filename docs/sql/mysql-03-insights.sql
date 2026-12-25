-- 仅适用于已处于 0003 的库，执行一次
CREATE TABLE IF NOT EXISTS insight_jobs (
	id VARCHAR(32) NOT NULL,
	service_id INTEGER NOT NULL,
	created_at DATETIME NOT NULL,
	kind VARCHAR(12) NOT NULL,
	status VARCHAR(12) NOT NULL,
	head VARCHAR(100) NOT NULL,
	base VARCHAR(100),
	scan_id VARCHAR(32),
	engine VARCHAR(80),
	runner_id VARCHAR(80),
	lease VARCHAR(64),
	expires_at DATETIME,
	error TEXT,
	params JSON NOT NULL,
	CONSTRAINT pk_insight_jobs PRIMARY KEY (id),
	CONSTRAINT fk_insight_jobs_service_id_services FOREIGN KEY(service_id) REFERENCES services (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE INDEX ix_insight_jobs_runner_status ON insight_jobs (runner_id, status);

CREATE INDEX ix_insight_jobs_service_time ON insight_jobs (service_id, created_at);

CREATE TABLE IF NOT EXISTS insight_points (
	id VARCHAR(32) NOT NULL,
	job_id VARCHAR(32) NOT NULL,
	scan_id VARCHAR(32) NOT NULL,
	revision INTEGER NOT NULL,
	status VARCHAR(12) NOT NULL,
	detail JSON NOT NULL,
	history JSON NOT NULL,
	CONSTRAINT pk_insight_points PRIMARY KEY (id),
	CONSTRAINT fk_insight_points_job_id_insight_jobs FOREIGN KEY(job_id) REFERENCES insight_jobs (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE INDEX ix_insight_points_job ON insight_points (job_id);

CREATE INDEX ix_insight_points_scan ON insight_points (scan_id);
UPDATE alembic_version SET version_num='0004' WHERE version_num='0003';
