"""v_results: add founder_confirmed and founder_confidence

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-07
"""
from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

V_RESULTS = """
CREATE VIEW v_results AS
WITH pm AS (
    SELECT
        company_id,
        COUNT(*) AS pm_role_count,
        GROUP_CONCAT(title, ' · ') AS pm_titles,
        JSON_GROUP_ARRAY(JSON_OBJECT(
            'title', title, 'location', location, 'job_url', job_url,
            'posted_at', posted_at, 'link_status', link_status
        )) AS pm_jobs_json,
        MAX(last_seen_at) AS hiring_seen_at
    FROM (
        SELECT * FROM job_posting
        WHERE is_pm = 1 AND closed_at IS NULL
        ORDER BY posted_at DESC
    )
    GROUP BY company_id
),
first_job AS (
    SELECT company_id, job_url FROM (
        SELECT company_id, job_url,
               ROW_NUMBER() OVER (PARTITION BY company_id ORDER BY posted_at DESC, id) AS rn
        FROM job_posting WHERE is_pm = 1 AND closed_at IS NULL
    ) WHERE rn = 1
),
funding AS (
    SELECT * FROM (
        SELECT s.*, ROW_NUMBER() OVER (PARTITION BY company_id ORDER BY date DESC, id DESC) AS rn
        FROM signal s WHERE type = 'funding'
    ) WHERE rn = 1
),
latest_draft AS (
    SELECT person_id, status FROM (
        SELECT person_id, status,
               ROW_NUMBER() OVER (PARTITION BY person_id ORDER BY updated_at DESC, id DESC) AS rn
        FROM draft
    ) WHERE rn = 1
)
SELECT
    c.id AS company_id,
    c.name AS company,
    c.domain AS domain,
    c.market AS market,
    c.hq_city AS hq_city,
    c.stage AS company_stage,
    c.size_band AS size_band,
    c.size_method AS size_method,
    c.size_confidence AS size_confidence,
    f.round AS funding_round,
    f.amount_usd AS funding_amount_usd,
    f.date AS funding_date,
    f.source_url AS funding_url,
    pm.pm_role_count AS pm_role_count,
    pm.pm_titles AS pm_titles,
    pm.pm_jobs_json AS pm_jobs_json,
    fj.job_url AS job_url,
    c.careers_url AS careers_url,
    p.id AS person_id,
    p.full_name AS founder,
    p.title AS founder_title,
    p.evidence_quote AS evidence_quote,
    p.source_url AS founder_source_url,
    p.confirmed AS founder_confirmed,
    p.confidence AS founder_confidence,
    e.rule AS email_rule,
    e.address AS founder_email,
    e.mx_ok AS mx_ok,
    e.collision_flag AS collision_flag,
    c.icp_score AS icp_score,
    c.freezone AS freezone,
    CASE
        WHEN dnc_a.id IS NOT NULL OR dnc_d.id IS NOT NULL THEN 'do_not_contact'
        ELSE d.status
    END AS draft_status,
    (pm.company_id IS NOT NULL) AS has_hiring,
    (f.company_id IS NOT NULL) AS has_funding
FROM company c
LEFT JOIN pm ON pm.company_id = c.id
LEFT JOIN first_job fj ON fj.company_id = c.id
LEFT JOIN funding f ON f.company_id = c.id
LEFT JOIN person p ON p.company_id = c.id
LEFT JOIN email_address e ON e.person_id = p.id
LEFT JOIN latest_draft d ON d.person_id = p.id
LEFT JOIN do_not_contact dnc_a ON dnc_a.address IS NOT NULL AND dnc_a.address = e.address
LEFT JOIN do_not_contact dnc_d ON dnc_d.domain IS NOT NULL AND dnc_d.domain = c.domain
WHERE pm.company_id IS NOT NULL OR f.company_id IS NOT NULL
"""


def upgrade() -> None:
    op.execute("DROP VIEW IF EXISTS v_results")
    op.execute(V_RESULTS)


def downgrade() -> None:
    import importlib.util
    from pathlib import Path

    path = Path(__file__).with_name("0003_v_results_freezone.py")
    spec = importlib.util.spec_from_file_location("v_results_0003", path)
    assert spec and spec.loader
    prev = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(prev)
    op.execute("DROP VIEW IF EXISTS v_results")
    op.execute(prev.V_RESULTS)
