-- Recognition owns these documents; pictures and embeddings are never stored here.
CREATE SCHEMA IF NOT EXISTS recognition;
CREATE TABLE recognition.results (
    photo_id text PRIMARY KEY,
    payload_digest text NOT NULL,
    session_id text NOT NULL,
    job_id text UNIQUE NOT NULL,
    result_id text UNIQUE NOT NULL,
    job jsonb NOT NULL CHECK (jsonb_typeof(job) = 'object'),
    result jsonb NOT NULL CHECK (jsonb_typeof(result) = 'object')
);
