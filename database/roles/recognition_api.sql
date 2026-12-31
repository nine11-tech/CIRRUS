-- The Recognition read API (services/recognition/HTTP.md): read-only.
GRANT USAGE ON SCHEMA recognition TO recognition_api;
GRANT SELECT ON recognition.results TO recognition_api;
