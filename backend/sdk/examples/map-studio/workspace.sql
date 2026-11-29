-- Disposable desktop fixture. Each row stores the native GeoJSON for one point layer.
CREATE TABLE layers (
    id TEXT PRIMARY KEY NOT NULL CHECK (length(id) > 0 AND id NOT GLOB '*[^a-z0-9-]*'),
    revision INTEGER NOT NULL CHECK (revision >= 1),
    geojson TEXT NOT NULL CHECK (json_valid(geojson))
);
CREATE TABLE desktop (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    selected TEXT NOT NULL REFERENCES layers(id)
);
CREATE TRIGGER advance_revision BEFORE UPDATE ON layers
WHEN NEW.id <> OLD.id OR NEW.revision <= OLD.revision
BEGIN
    SELECT RAISE(ABORT, 'A layer edit requires its original ID and a newer revision');
END;
INSERT INTO layers VALUES
    ('harbor', 7, '{"type":"FeatureCollection","name":"Harbor markers","features":[{"type":"Feature","geometry":{"type":"Point","coordinates":[-122.40,37.80]},"properties":{"name":"Pier"}},{"type":"Feature","geometry":{"type":"Point","coordinates":[-122.43,37.79]},"properties":{"name":"Buoy"}}]}'),
    ('upland', 7, '{"type":"FeatureCollection","name":"Upland checkpoints","features":[{"type":"Feature","geometry":{"type":"Point","coordinates":[-122.48,37.77]},"properties":{"name":"Trailhead"}}]}');
INSERT INTO desktop VALUES (1, 'harbor');
