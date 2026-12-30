"""
projects/geo.py

UTM / datum handling for project site locations.

Canonical storage is WGS84 (EPSG:4326) on ``Project.gps_location``; the
original UTM input is kept alongside it for audit. All conversion goes
through pyproj so datum shifts (e.g. Adindan -> WGS84) are handled by
the proper EPSG pipeline rather than by hand-rolled math.
"""

from pyproj import Transformer

DATUM_WGS84 = 'wgs84'
DATUM_ADINDAN = 'adindan'

DATUM_CHOICES = (
    (DATUM_WGS84, 'WGS84'),
    (DATUM_ADINDAN, 'Adindan'),
)

INPUT_MODE_CHOICES = (
    ('utm', 'UTM'),
    ('decimal', 'Decimal lat/lon'),
    ('map', 'Map click'),
)

POSITION_METHOD_CHOICES = (
    ('gps', 'GPS'),
    ('total_station', 'Total station'),
    ('map', 'Map'),
    ('other', 'Other'),
)

HEMISPHERE_CHOICES = (('N', 'N'), ('S', 'S'))

# Adindan UTM CRSs exist only for northern zones 33-38 (EPSG:20133-20138).
ADINDAN_ZONES = range(33, 39)

# Plausibility window for Ethiopia — used for warnings only, never blocking.
ETHIOPIA_BBOX = (3.0, 33.0, 15.0, 48.0)  # min_lat, min_lon, max_lat, max_lon

EASTING_RANGE = (100_000, 900_000)
NORTHING_RANGE = (0, 10_000_000)


def source_epsg(datum, zone, hemisphere):
    """EPSG code of the UTM CRS for the given datum/zone/hemisphere."""
    datum = (datum or DATUM_WGS84).lower()
    if datum == DATUM_WGS84:
        return (32600 if hemisphere == 'N' else 32700) + int(zone)
    if datum == DATUM_ADINDAN:
        if hemisphere != 'N':
            raise ValueError('Adindan UTM is only defined for the northern hemisphere.')
        if int(zone) not in ADINDAN_ZONES:
            raise ValueError(
                f'Adindan UTM is only defined for zones '
                f'{ADINDAN_ZONES.start}-{ADINDAN_ZONES.stop - 1}N.'
            )
        return 20100 + int(zone)
    raise ValueError(f'Unsupported datum: {datum}')


def utm_to_wgs84(zone, hemisphere, easting, northing, datum=DATUM_WGS84):
    """
    Convert UTM to WGS84. Returns (lon, lat, source_epsg).
    Raises ValueError for unsupported datum/zone/hemisphere combos.
    """
    epsg = source_epsg(datum, zone, hemisphere)
    transformer = Transformer.from_crs(f'EPSG:{epsg}', 'EPSG:4326', always_xy=True)
    lon, lat = transformer.transform(float(easting), float(northing))
    return lon, lat, epsg


def wgs84_to_utm(lon, lat, datum=DATUM_WGS84):
    """
    Convert WGS84 to UTM, auto-detecting zone and hemisphere.
    Returns (zone, hemisphere, easting, northing, source_epsg).
    """
    zone = zone_for_longitude(lon)
    hemisphere = 'N' if lat >= 0 else 'S'
    epsg = source_epsg(datum, zone, hemisphere)
    transformer = Transformer.from_crs('EPSG:4326', f'EPSG:{epsg}', always_xy=True)
    easting, northing = transformer.transform(float(lon), float(lat))
    return zone, hemisphere, easting, northing, epsg


def zone_for_longitude(lon):
    """UTM zone containing the given longitude (1-60)."""
    return max(1, min(60, int((float(lon) + 180) // 6) + 1))


def in_ethiopia(lat, lon):
    min_lat, min_lon, max_lat, max_lon = ETHIOPIA_BBOX
    return min_lat <= lat <= max_lat and min_lon <= lon <= max_lon


def plausibility_warnings(lat, lon, zone=None, hemisphere=None):
    """
    Non-blocking sanity checks on a resolved WGS84 point. Optionally
    compares against the declared UTM zone/hemisphere.
    """
    warnings = []
    if in_ethiopia(lat, lon):
        return warnings  # inside Ethiopia: nothing further to warn about

    warnings.append(
        'Point falls outside Ethiopia — check zone, hemisphere and datum.'
    )
    if zone is not None and zone_for_longitude(lon) != int(zone):
        warnings.append(
            f'Resolved longitude {lon:.3f} sits in UTM zone '
            f'{zone_for_longitude(lon)}, not {zone} — wrong zone?'
        )
    if hemisphere == 'S' and lat > 0:
        warnings.append(
            'Southern hemisphere was selected but the point resolved '
            'north of the equator — check hemisphere.'
        )
    return warnings


def validate_utm(zone, hemisphere, easting, northing, datum):
    """
    Validate a UTM input set and convert it.

    Returns (errors, warnings, resolved) where resolved is
    {'lon': .., 'lat': .., 'source_epsg': ..} or None on errors.
    """
    errors = {}

    try:
        zone = int(zone)
        if not 1 <= zone <= 60:
            raise ValueError
    except (TypeError, ValueError):
        errors['utm_zone'] = 'Zone must be an integer between 1 and 60.'

    hemisphere = str(hemisphere or '').upper()
    if hemisphere not in ('N', 'S'):
        errors['utm_hemisphere'] = 'Hemisphere must be N or S.'

    try:
        easting = float(easting)
        if not EASTING_RANGE[0] <= easting <= EASTING_RANGE[1]:
            raise ValueError
    except (TypeError, ValueError):
        errors['utm_easting'] = (
            f'Easting must be between {EASTING_RANGE[0]:,} and '
            f'{EASTING_RANGE[1]:,} metres.'
        )

    try:
        northing = float(northing)
        if not NORTHING_RANGE[0] <= northing <= NORTHING_RANGE[1]:
            raise ValueError
    except (TypeError, ValueError):
        errors['utm_northing'] = (
            f'Northing must be between {NORTHING_RANGE[0]:,} and '
            f'{NORTHING_RANGE[1]:,} metres.'
        )

    if errors:
        return errors, [], None

    try:
        lon, lat, epsg = utm_to_wgs84(zone, hemisphere, easting, northing, datum)
    except ValueError as exc:
        return {'utm': str(exc)}, [], None

    warnings = plausibility_warnings(lat, lon, zone=zone, hemisphere=hemisphere)

    # If the point landed nowhere near Ethiopia, check whether swapping
    # easting/northing produces a plausible point — a classic data-entry error.
    if not in_ethiopia(lat, lon):
        try:
            swap_lon, swap_lat, _ = utm_to_wgs84(
                zone, hemisphere, northing, easting, datum
            )
            if in_ethiopia(swap_lat, swap_lon):
                warnings.append(
                    'Easting and northing look swapped — swapping them gives '
                    f'a point inside Ethiopia ({swap_lat:.3f}, {swap_lon:.3f}).'
                )
        except ValueError:
            pass

    return errors, warnings, {
        'lon': lon, 'lat': lat, 'source_epsg': epsg,
        'zone': zone, 'hemisphere': hemisphere,
        'easting': easting, 'northing': northing,
    }


def to_dms(value, is_lat):
    """Decimal degrees -> 'DDD°MM′SS.S″H' string."""
    if is_lat:
        hemi = 'N' if value >= 0 else 'S'
    else:
        hemi = 'E' if value >= 0 else 'W'
    v = abs(float(value))
    d = int(v)
    m_full = (v - d) * 60
    m = int(m_full)
    s = (m_full - m) * 60
    return f"{d}°{m:02d}′{s:04.1f}″{hemi}"
