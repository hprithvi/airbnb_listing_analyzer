-- Run once on a database created before the unique indexes in schema.sql existed.
-- booking_events and occupancy_estimates are derived data: they are cleared here and
-- rebuilt by `python main.py analyze`. Old booking events counted past dates as bookings.

TRUNCATE booking_events, occupancy_estimates;

UPDATE listings l SET grid_cell_id = keep.id
FROM grid_cells g
JOIN (
    SELECT MIN(id) AS id, city, lat_min, lat_max, lon_min, lon_max, grid_size
    FROM grid_cells
    GROUP BY city, lat_min, lat_max, lon_min, lon_max, grid_size
) keep USING (city, lat_min, lat_max, lon_min, lon_max, grid_size)
WHERE l.grid_cell_id = g.id AND g.id <> keep.id;

DELETE FROM grid_cells g
USING grid_cells k
WHERE g.city = k.city
  AND g.lat_min = k.lat_min AND g.lat_max = k.lat_max
  AND g.lon_min = k.lon_min AND g.lon_max = k.lon_max
  AND g.grid_size = k.grid_size
  AND g.id > k.id;
