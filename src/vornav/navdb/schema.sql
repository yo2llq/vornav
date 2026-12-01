-- VOR-Fix navigation database (SQLite).  Read-only at run time.
PRAGMA user_version = 2;

CREATE TABLE meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE stations (
    id                 INTEGER PRIMARY KEY,
    source             TEXT    NOT NULL,            -- e.g. 'openaip'
    ext_id             TEXT,                        -- id in the source data
    ident              TEXT    NOT NULL,            -- Morse ident, e.g. 'TIM'
    name               TEXT    NOT NULL DEFAULT '',
    type               TEXT    NOT NULL,            -- VOR, VOR-DME, VORTAC, DVOR, DVOR-DME, DVORTAC
    freq_khz           INTEGER NOT NULL,
    lat                REAL    NOT NULL,            -- WGS-84 degrees
    lon                REAL    NOT NULL,
    elev_ft            REAL    NOT NULL DEFAULT 0,
    var_deg            REAL,                        -- station declination, east positive; NULL = unknown
    var_source         TEXT    NOT NULL DEFAULT '', -- where var_deg came from: openaip | ourairports | aip | inflight | ...
    aligned_true_north INTEGER NOT NULL DEFAULT 0,  -- 1: radials are referenced to true north
    range_nm           REAL    NOT NULL DEFAULT 0,
    country            TEXT    NOT NULL DEFAULT ''
);

CREATE INDEX idx_stations_freq ON stations (freq_khz);

CREATE VIRTUAL TABLE stations_rt USING rtree (id, min_lat, max_lat, min_lon, max_lon);
