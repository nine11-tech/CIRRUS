-- The Recognition worker with CIRRUS_RECOGNITION_PERSIST_RESULTS=1 (services/recognition/HTTP.md):
-- it records each terminal result and never changes one.
GRANT USAGE ON SCHEMA recognition TO recognition_worker;
GRANT SELECT, INSERT ON recognition.results TO recognition_worker;
