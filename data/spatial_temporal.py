"""Bounded on-disk broad phase for requested-time sector envelopes."""

import math

TIME_ORIGIN = 2451544.5
# A time seam can return both adjacent windows from the outward-rounded tree.
# Cap that broad phase independently of the 16 admitted exact-time sectors.
MAX_RAW_HITS = 64

RTREE_SCHEMA = '''
CREATE VIRTUAL TABLE bounds USING rtree(rowid,min_x,max_x,min_y,max_y,min_z,max_z,min_t,max_t);
'''

SPATIAL_SCHEMA = '''
CREATE TABLE envelopes(
    rowid INTEGER PRIMARY KEY, sector_id TEXT NOT NULL REFERENCES sectors(id),
    bucket INTEGER NOT NULL, start REAL NOT NULL, stop REAL NOT NULL,
    CHECK(start < stop), UNIQUE(sector_id,bucket,start)
);
''' + RTREE_SCHEMA


def insert_envelope(db, sector_id, bucket, start, stop, box):
    if (type(bucket) is not int or bucket < 0 or bucket >= 2**24
            or not math.isfinite(start) or not math.isfinite(stop) or start >= stop
            or len(box) != 6 or not all(math.isfinite(value) and abs(value) <= 1e30 for value in box)
            or any(box[axis] > box[axis + 1] for axis in (0, 2, 4))):
        raise ValueError('invalid temporal envelope')
    previous = db.execute('''SELECT stop FROM envelopes
        WHERE sector_id=? AND bucket=? ORDER BY start DESC LIMIT 1''', (sector_id, bucket)).fetchone()
    if previous is not None and previous[0] > start:
        raise ValueError('overlapping or unsorted sector coverage')
    row = db.execute('INSERT INTO envelopes(sector_id,bucket,start,stop) VALUES (?,?,?,?)',
                     (sector_id, bucket, start, stop))
    db.execute('INSERT INTO bounds VALUES (?,?,?,?,?,?,?,?,?)',
               (row.lastrowid, *box, start - TIME_ORIGIN, stop - TIME_ORIGIN))


def candidate_rows(db, center, radius, bucket, limit, *, jd=None):
    # R-tree coordinates round outward. Round the request cube outward too,
    # so a touching center cannot be lost to arithmetic at its boundary.
    constraints = [bound
                   for value in center
                   for bound in (math.nextafter(value - radius, -math.inf),
                                 math.nextafter(value + radius, math.inf))]
    index_time = bucket if jd is None else jd - TIME_ORIGIN
    constraints.extend((index_time, index_time))
    filter_sql = '''b.max_x>=? AND b.min_x<=? AND b.max_y>=? AND b.min_y<=?
        AND b.max_z>=? AND b.min_z<=? AND b.min_t<=? AND b.max_t>=?'''
    if jd is not None:
        # Keep the exact binary64 endpoints outside the float32 R-tree.
        # Limit before exact filtering as well: many false hits at the same
        # rounded time cannot force an unbounded scan of joined envelope rows.
        constraints.extend((MAX_RAW_HITS + 1, MAX_RAW_HITS, jd, jd, MAX_RAW_HITS, limit))
        return db.execute(f'''WITH raw_hits AS MATERIALIZED (
                SELECT rowid,min_x,max_x,min_y,max_y,min_z,max_z FROM bounds b
                WHERE {filter_sql} LIMIT ?
            ), admission AS MATERIALIZED (SELECT count(*) AS hits FROM raw_hits)
            SELECT e.sector_id,s.object_count,b.min_x,b.max_x,b.min_y,b.max_y,b.min_z,b.max_z,a.hits
            FROM admission a CROSS JOIN raw_hits b
            CROSS JOIN envelopes e ON e.rowid=b.rowid CROSS JOIN sectors s ON s.id=e.sector_id
            WHERE a.hits<=? AND e.start<=? AND e.stop>?
            UNION ALL SELECT NULL,0,NULL,NULL,NULL,NULL,NULL,NULL,hits FROM admission WHERE hits>?
            LIMIT ?''', constraints).fetchall()
    constraints.append(limit)
    # CROSS JOIN pins the R-tree as the driver, including on dense or empty
    # requests. The other tables are point reads after its spatial/time filter.
    return db.execute(f'''SELECT e.sector_id,s.object_count FROM bounds b
        CROSS JOIN envelopes e ON e.rowid=b.rowid CROSS JOIN sectors s ON s.id=e.sector_id
        WHERE {filter_sql} LIMIT ?''', constraints).fetchall()
