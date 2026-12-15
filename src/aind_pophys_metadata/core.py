"""The CoreMetadata class and schema-agnostic readers"""

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from aind_data_schema.components.configs import (
    ImagingConfig,
    LaserConfig,
    PlanarImage,
)
from aind_data_schema.components.coordinates import Scale

from aind_pophys_metadata import io
from aind_pophys_metadata.io import (
    PLATFORM_FILE,
    SchemaVersion,
    object_type_value,
    require,
)
from aind_pophys_metadata.naming import build_fov_ids

logger = logging.getLogger(__name__)

# v2 discriminator values, read from the schema classes (not hardcoded) so
# they track the installed aind-data-schema version.
_V2_IMAGING_CONFIG_TYPE = object_type_value(ImagingConfig)
# PlanarImageStack describes stack/channel acquisition, not a time-series FOV.
_V2_FOV_IMAGE_TYPE = object_type_value(PlanarImage)
_V2_SCALE_TYPE = object_type_value(Scale)
_V2_LASER_CONFIG_TYPE = object_type_value(LaserConfig)

DEFAULT_LENGTH_UNIT = "micrometer"

# The data stream covering an epoch carries that epoch's TIFF stem in its
# notes, in v1 and v2 alike. Checked against 60 raw Bergamo assets: all 60
# carried this note and the v1-only output_parameters.tiff_stem, agreeing.
_TIFF_STEM_NOTE_PREFIX = "tiff_stem:"
_TIFF_STEM_KEY = "tiff_stem"


# ---------------------------------------------------------------------------
# Frame rate
# ---------------------------------------------------------------------------


def _frame_rate_v1(session: dict) -> Optional[float]:
    """Frame rate from a v1 session: first ophys_fov carrying a frame_rate.

    Parameters
    ----------
    session : dict
        Raw ``session.json`` dict.

    Returns
    -------
    float or None
        The frame rate in Hz, or ``None`` if no FOV declares one.
    """
    for stream in session.get("data_streams") or []:
        for fov in stream.get("ophys_fovs") or []:
            if fov.get("frame_rate") is not None:
                return float(fov["frame_rate"])
    return None


def _frame_rate_v2(acquisition: dict) -> Optional[float]:
    """Frame rate from a v2 ``ImagingConfig.sampling_strategy.frame_rate``.

    Parameters
    ----------
    acquisition : dict
        Raw ``acquisition.json`` dict.

    Returns
    -------
    float or None
        The frame rate in Hz, or ``None`` if no imaging config declares one.
    """
    for stream in acquisition.get("data_streams") or []:
        for config in stream.get("configurations") or []:
            if config.get("object_type") == _V2_IMAGING_CONFIG_TYPE:
                sampling = config.get("sampling_strategy") or {}
                if sampling.get("frame_rate") is not None:
                    return float(sampling["frame_rate"])
    return None


def _frame_rate_platform(platform: dict) -> Optional[float]:
    """Frame rate from a v1 ``platform.json`` imaging_plane_groups fallback.

    Parameters
    ----------
    platform : dict
        Raw ``platform.json`` dict.

    Returns
    -------
    float or None
        The acquisition frame rate in Hz, or ``None`` if unavailable.
    """
    groups = platform.get("imaging_plane_groups") or []
    if groups and groups[0].get("acquisition_framerate_Hz") is not None:
        return float(groups[0]["acquisition_framerate_Hz"])
    return None


def _frame_rate_minimal(blob: dict) -> Optional[float]:
    """Frame rate from a minimal ``metadata.json``.

    Parameters
    ----------
    blob : dict
        Raw ``metadata.json`` dict.

    Returns
    -------
    float or None
        The frame rate in Hz, or ``None`` when the key is absent.
    """
    return _as_float(blob.get("frame_rate"))


# ---------------------------------------------------------------------------
# Identifiers
# ---------------------------------------------------------------------------


def _subject_id(
    core_raw: dict,
    subject_raw: Optional[dict] = None,
) -> Optional[str]:
    """Subject identifier — canonical from the core acquisition dict.

    Reads ``subject_id`` from the session/acquisition file (the canonical
    source); falls back to ``subject.json`` only when the core file omits it.

    Parameters
    ----------
    core_raw : dict
        Raw ``session.json`` / ``acquisition.json`` dict.
    subject_raw : dict, optional
        Raw ``subject.json`` dict, used only as a fallback.

    Returns
    -------
    str or None
        The subject id, or ``None`` if no source provides one.
    """
    value = core_raw.get("subject_id")
    if value is None and subject_raw is not None:
        value = subject_raw.get("subject_id")
    return None if value is None else str(value)


def _dataset_name(
    data_description_raw: Optional[dict] = None,
    core_raw: Optional[dict] = None,
) -> Optional[str]:
    """Dataset name — canonical from ``data_description.json``.

    Falls back to a ``dataset_name`` key on the core dict, which is how a
    minimal document supplies it. Note the precedence is the opposite of
    :func:`_subject_id`'s, which prefers the core file.

    Parameters
    ----------
    data_description_raw : dict, optional
        Raw ``data_description.json`` dict, or ``None`` when absent.
    core_raw : dict, optional
        Raw core metadata dict, used only as a fallback.

    Returns
    -------
    str or None
        The dataset name, or ``None`` if no source provides one.
    """
    name = (data_description_raw or {}).get("name")
    if name is None:
        name = (core_raw or {}).get("dataset_name")
    return None if name is None else str(name)


# ---------------------------------------------------------------------------
# Coercion and units
# ---------------------------------------------------------------------------

# An explicit table rather than a unit library: the set of units these
# documents carry is closed, and an unrecognised one must be visible.
_MICROMETERS_PER_UNIT = {
    "micrometer": 1.0,
    "micrometre": 1.0,
    "micron": 1.0,
    "microns": 1.0,
    "um": 1.0,
    "µm": 1.0,
    "nanometer": 1e-3,
    "nanometre": 1e-3,
    "nm": 1e-3,
    "millimeter": 1e3,
    "millimetre": 1e3,
    "mm": 1e3,
    "centimeter": 1e4,
    "centimetre": 1e4,
    "cm": 1e4,
    "meter": 1e6,
    "metre": 1e6,
    "m": 1e6,
}

# Real v1 assets spell fov_scale_factor_unit as "um/pixel"; the denominator
# is implied by the field, so strip it before lookup.
_PER_PIXEL_SUFFIXES = ("/pixel", "/pix", "/px", " per pixel")


def _as_float(value: Any) -> Optional[float]:
    """Coerce a raw metadata value to float, or return ``None``.

    Parameters
    ----------
    value : Any
        Raw value from the metadata dict; strings are common in v1.

    Returns
    -------
    float or None
        The coerced value, or ``None`` when absent or uncoercible.
    """
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        logger.warning("Ignoring non-numeric metadata value %r", value)
        return None


def _to_micrometers(
    value: Optional[float], unit: Optional[str]
) -> Optional[float]:
    """Convert a length to micrometres, or return ``None`` if it cannot be.

    An unrecognised unit warns and yields ``None`` rather than assuming
    micrometres, so a caller can refuse to default instead of being handed a
    value wrong by a factor of a thousand.

    Parameters
    ----------
    value : float or None
        The magnitude.
    unit : str or None
        The unit ``value`` is expressed in; ``None`` is read as micrometres,
        matching the schema default.

    Returns
    -------
    float or None
        The value in micrometres, or ``None``.
    """
    if value is None:
        return None
    if unit is None:
        return float(value)
    text = str(unit).strip().lower()
    for suffix in _PER_PIXEL_SUFFIXES:
        if text.endswith(suffix):
            text = text[: -len(suffix)].strip()
            break
    factor = _MICROMETERS_PER_UNIT.get(text)
    if factor is None:
        logger.warning(
            "Unrecognised length unit %r; not converting to micrometres.",
            unit,
        )
        return None
    return float(value) * factor


# ---------------------------------------------------------------------------
# FOV / plane naming
# ---------------------------------------------------------------------------


def _as_int(value: Any) -> Optional[int]:
    """Coerce a raw metadata value to int, or return ``None``.

    An explicit JSON ``null`` is distinct from an absent key: ``dict.get``
    returns the ``None`` rather than the default, so a bare ``int(...)``
    raises ``TypeError`` on a field a real asset is allowed to leave blank.

    Parameters
    ----------
    value : Any
        Raw value from the metadata dict; strings are common in v1.

    Returns
    -------
    int or None
        The coerced value, or ``None`` when absent or uncoercible.
    """
    if value is None:
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError, OverflowError):
        logger.warning("Ignoring non-numeric metadata value %r", value)
        return None


def _acronym_from_targeted_structure(value: Any) -> Optional[str]:
    """Extract a structure acronym from a v1/v2 ``targeted_structure`` value.

    The field type changed across schema versions, so tolerate all shapes:
    a bare acronym string, a dict carrying an ``"acronym"`` key, or absent.

    Parameters
    ----------
    value : Any
        The raw ``targeted_structure`` value.

    Returns
    -------
    str or None
        The acronym, or ``None`` when none is available.
    """
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        acronym = value.get("acronym")
        return str(acronym) if acronym is not None else None
    return None


def _pairs_from_records(
    records: List[Dict[str, Any]],
) -> List[Tuple[int, Optional[str]]]:
    """Reduce plane records to the ``(plane_index, acronym)`` pairs.

    Parameters
    ----------
    records : list of dict
        Plane records from a ``get_plane_records_*`` reader.

    Returns
    -------
    list of (int, str or None)
        Unsorted per-plane pairs.
    """
    return [(record["plane_index"], record["structure"]) for record in records]


def _deduplicate_plane_records(
    records: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Collapse repeated descriptions of the same physical plane.

    Some single-plane v1 sessions store an ``ophys_fov`` on every epoch data
    stream. The v2 upgrader preserves those epoch-level descriptions as
    repeated ``PlanarImage``
    entries. Both layouts can therefore describe one physical plane more
    than once. Identical records are safe to collapse; conflicting records
    are not, because choosing one would hide a metadata inconsistency.

    Parameters
    ----------
    records : list of dict
        Normalized per-plane records.

    Returns
    -------
    list of dict
        One record per physical plane, retaining first-seen order.

    Raises
    ------
    ValueError
        If records with one plane index disagree.
    """
    unique: Dict[int, Dict[str, Any]] = {}
    for record in records:
        plane_index = record["plane_index"]
        if plane_index not in unique:
            unique[plane_index] = record
            continue
        if unique[plane_index] != record:
            raise ValueError(
                "Conflicting metadata for physical plane index "
                f"{plane_index}: repeated plane records disagree."
            )
    return list(unique.values())


# ---------------------------------------------------------------------------
# Per-plane records
# ---------------------------------------------------------------------------

# Plane records are plain dicts, so a new per-plane field is additive.
# Keys: plane_index, structure, depth, depth_unit, coupled_plane_index,
# channel_name, scale_factor, scale_factor_unit, um_per_pixel, width, height.


def _plane_records_v1(session: dict) -> List[Dict[str, Any]]:
    """Rich per-plane records from a v1 ``session.json``.

    v1 layout: ``data_streams[*].ophys_fovs[*]``; each FOV may carry an
    ``index`` (defaults to 0 for single-plane) and a ``targeted_structure``.

    Parameters
    ----------
    session : dict
        Raw ``session.json`` dict.

    Returns
    -------
    list of dict
        Unsorted per-plane records.
    """
    records: List[Dict[str, Any]] = []
    for stream in session.get("data_streams") or []:
        for fov in stream.get("ophys_fovs") or []:
            unit = (
                fov.get("fov_coordinate_unit")
                or fov.get("fov_scale_factor_unit")
                or DEFAULT_LENGTH_UNIT
            )
            scale_factor = _as_float(fov.get("fov_scale_factor"))
            records.append(
                {
                    "plane_index": _as_int(fov.get("index")) or 0,
                    "structure": _acronym_from_targeted_structure(
                        fov.get("targeted_structure")
                    ),
                    "depth": _as_float(fov.get("imaging_depth")),
                    "depth_unit": fov.get("imaging_depth_unit")
                    or DEFAULT_LENGTH_UNIT,
                    "coupled_plane_index": _as_int(
                        fov.get("coupled_fov_index")
                    ),
                    "channel_name": None,
                    "scale_factor": scale_factor,
                    "scale_factor_unit": unit,
                    "um_per_pixel": _to_micrometers(scale_factor, unit),
                    "width": _as_int(fov.get("fov_width")),
                    "height": _as_int(fov.get("fov_height")),
                }
            )
    return records


def _plane_records_v2(acquisition: dict) -> List[Dict[str, Any]]:
    """Rich per-plane records from a v2 ``acquisition.json``.

    Layout: ``data_streams[*].configurations[ImagingConfig].images[*]
    .planes[*]``.

    Parameters
    ----------
    acquisition : dict
        Raw ``acquisition.json`` dict.

    Returns
    -------
    list of dict
        Unsorted per-plane records.
    """
    records: List[Dict[str, Any]] = []
    for config in _imaging_configs_v2(acquisition):
        axis_unit = _axis_unit_v2(acquisition, config)
        for image in config.get("images") or []:
            if image.get("object_type") != _V2_FOV_IMAGE_TYPE:
                continue
            dimensions = (image.get("dimensions") or {}).get("scale") or []
            scale_factor = _first_scale_v2(
                image.get("image_to_acquisition_transform")
            )
            unit = (
                axis_unit
                or image.get("dimensions_unit")
                or DEFAULT_LENGTH_UNIT
            )
            for plane in image.get("planes") or []:
                records.append(
                    {
                        "plane_index": _as_int(plane.get("plane_index")) or 0,
                        "structure": _acronym_from_targeted_structure(
                            plane.get("targeted_structure")
                        ),
                        "depth": _as_float(plane.get("depth")),
                        "depth_unit": plane.get("depth_unit")
                        or DEFAULT_LENGTH_UNIT,
                        "coupled_plane_index": _as_int(
                            plane.get("coupled_plane_index")
                        ),
                        "channel_name": image.get("channel_name"),
                        "scale_factor": scale_factor,
                        "scale_factor_unit": unit,
                        "um_per_pixel": _to_micrometers(scale_factor, unit),
                        "width": (
                            _as_int(dimensions[0])
                            if len(dimensions) > 0
                            else None
                        ),
                        "height": (
                            _as_int(dimensions[1])
                            if len(dimensions) > 1
                            else None
                        ),
                    }
                )
    return records


def _plane_records_minimal(blob: dict) -> List[Dict[str, Any]]:
    """Rich per-plane records from a minimal ``metadata.json``.

    Each entry of ``planes`` carries the same key names the records use, so
    the read is a copy with coercion. ``plane_index`` defaults to the entry's
    position, and ``um_per_pixel`` is already in micrometres by definition.

    Parameters
    ----------
    blob : dict
        Raw ``metadata.json`` dict.

    Returns
    -------
    list of dict
        Per-plane records in document order.
    """
    records: List[Dict[str, Any]] = []
    for position, plane in enumerate(blob.get("planes") or []):
        um_per_pixel = _as_float(plane.get("um_per_pixel"))
        index = _as_int(plane.get("plane_index"))
        records.append(
            {
                "plane_index": position if index is None else index,
                "structure": plane.get("structure"),
                "depth": _as_float(plane.get("depth")),
                "depth_unit": plane.get("depth_unit") or DEFAULT_LENGTH_UNIT,
                "coupled_plane_index": _as_int(
                    plane.get("coupled_plane_index")
                ),
                "channel_name": plane.get("channel_name"),
                "scale_factor": um_per_pixel,
                "scale_factor_unit": DEFAULT_LENGTH_UNIT,
                "um_per_pixel": um_per_pixel,
                "width": _as_int(plane.get("width")),
                "height": _as_int(plane.get("height")),
            }
        )
    return records


# ---------------------------------------------------------------------------
# v2 traversal helpers
# ---------------------------------------------------------------------------


def _imaging_configs_v2(acquisition: dict) -> List[dict]:
    """Return the v2 ``ImagingConfig`` dicts of an acquisition.

    Parameters
    ----------
    acquisition : dict
        Raw ``acquisition.json`` dict.

    Returns
    -------
    list of dict
        The imaging configuration dicts, in document order.
    """
    configs = []
    for stream in acquisition.get("data_streams") or []:
        for config in stream.get("configurations") or []:
            if config.get("object_type") == _V2_IMAGING_CONFIG_TYPE:
                configs.append(config)
    return configs


def _axis_unit_v2(acquisition: dict, config: dict) -> Optional[str]:
    """Axis unit of the coordinate system an imaging config's images use.

    The imaging config's own coordinate system applies when it declares one;
    otherwise the acquisition's does.

    Parameters
    ----------
    acquisition : dict
        Raw ``acquisition.json`` dict.
    config : dict
        One of its ``ImagingConfig`` dicts.

    Returns
    -------
    str or None
        The first declared ``axis_unit``, or ``None`` when no coordinate
        system declares one.
    """
    for system in (
        config.get("local_coordinate_system"),
        config.get("coordinate_system"),
        acquisition.get("global_coordinate_system"),
        acquisition.get("coordinate_system"),
    ):
        unit = (system or {}).get("axis_unit")
        if unit:
            return unit
    return None


def _first_scale_v2(transforms: Any) -> Optional[float]:
    """First scale component of a v2 image-to-acquisition transform chain.

    Consumers need one isotropic number, so the first component wins.

    ``PlanarImage.dimensions`` is deliberately not read here: those are pixel
    dimensions, so reading them would silently yield e.g. 512.

    Parameters
    ----------
    transforms : Any
        Raw ``image_to_acquisition_transform`` list.

    Returns
    -------
    float or None
        The first scale component, or ``None`` when no ``Scale`` is present.
    """
    for transform in transforms or []:
        if not isinstance(transform, dict):
            continue
        if transform.get("object_type") != _V2_SCALE_TYPE:
            continue
        scale = transform.get("scale") or []
        if scale:
            return _as_float(scale[0])
    return None


# ---------------------------------------------------------------------------
# Wavelengths
# ---------------------------------------------------------------------------


def _excitation_wavelength_v1(session: dict) -> Optional[float]:
    """Excitation wavelength from v1 ``data_streams[*].light_sources``.

    Parameters
    ----------
    session : dict
        Raw ``session.json`` dict.

    Returns
    -------
    float or None
        The wavelength in nm, or ``None`` when no light source declares one.
    """
    for stream in session.get("data_streams") or []:
        for source in stream.get("light_sources") or []:
            wavelength = _as_float(source.get("wavelength"))
            if wavelength is not None:
                return wavelength
    return None


def _excitation_wavelength_v2(acquisition: dict) -> Optional[float]:
    """Excitation wavelength from the first v2 ``LaserConfig`` of a channel.

    Parameters
    ----------
    acquisition : dict
        Raw ``acquisition.json`` dict.

    Returns
    -------
    float or None
        The wavelength in nm, or ``None`` when no light source declares one.
    """
    for config in _imaging_configs_v2(acquisition):
        for channel in config.get("channels") or []:
            for source in channel.get("light_sources") or []:
                if source.get("object_type") not in (
                    None,
                    _V2_LASER_CONFIG_TYPE,
                ):
                    continue
                wavelength = _as_float(source.get("wavelength"))
                if wavelength is not None:
                    return wavelength
    return None


# ---------------------------------------------------------------------------
# Stimulus epochs
# ---------------------------------------------------------------------------


def _tiff_stems_by_start_time(core_raw: dict) -> Dict[Any, str]:
    """Index data-stream TIFF stems by stream start time.

    Parameters
    ----------
    core_raw : dict
        Raw core metadata dict.

    Returns
    -------
    dict
        Mapping of ``stream_start_time`` to TIFF stem.
    """
    stems: Dict[Any, str] = {}
    for stream in core_raw.get("data_streams") or []:
        notes = stream.get("notes") or ""
        if notes.startswith(_TIFF_STEM_NOTE_PREFIX):
            stems[stream.get("stream_start_time")] = notes[
                len(_TIFF_STEM_NOTE_PREFIX) :
            ]
    return stems


def _epoch_records(core_raw: dict) -> List[Dict[str, Any]]:
    """Stimulus epochs as plain dicts, for any schema version.

    No version parameter: the stream-notes join works for v1 and v2 alike,
    with ``output_parameters.tiff_stem`` as a fallback.

    Order is exactly as recorded. Document order is not chronological in real
    assets, and reordering would change which frames each epoch maps to.

    Parameters
    ----------
    core_raw : dict
        Raw core metadata dict.

    Returns
    -------
    list of dict
        One record per epoch with keys ``stimulus_name``, ``start_time``,
        ``tiff_stem`` (``None`` when the document carries neither route) and
        ``modalities``.
    """
    by_start_time = _tiff_stems_by_start_time(core_raw)
    epochs = _raw_epochs(core_raw)
    records: List[Dict[str, Any]] = []
    for epoch in epochs:
        start_time = epoch.get("stimulus_start_time", epoch.get("start_time"))
        from_notes = by_start_time.get(start_time)
        from_epoch = (epoch.get("output_parameters") or {}).get(
            _TIFF_STEM_KEY
        ) or epoch.get(_TIFF_STEM_KEY)
        if from_notes and from_epoch and from_notes != from_epoch:
            logger.warning(
                "Stimulus epoch %r at %s carries two disagreeing TIFF stems: "
                "stream note %r and output_parameters %r. Using the stream "
                "note. All 60 audited Bergamo assets agreed, so a "
                "disagreement means the rig-side convention has changed.",
                epoch.get("stimulus_name"),
                start_time,
                from_notes,
                from_epoch,
            )
        stem = from_notes or from_epoch
        modalities = (
            epoch.get("stimulus_modalities")
            if epoch.get("stimulus_modalities") is not None
            else epoch.get("modalities")
        )
        records.append(
            {
                "stimulus_name": epoch.get("stimulus_name"),
                "start_time": start_time,
                "tiff_stem": stem or None,
                "modalities": tuple(str(m) for m in modalities or []),
            }
        )
    return records


def _raw_epochs(core_raw: dict) -> List[dict]:
    """Return the raw epoch dicts, in the order recorded.

    Parameters
    ----------
    core_raw : dict
        Raw core metadata dict.

    Returns
    -------
    list of dict
        ``stimulus_epochs`` (v1, v2), else ``epochs`` (minimal).
    """
    epochs = core_raw.get("stimulus_epochs")
    if epochs is None:
        epochs = core_raw.get("epochs") or []
    return list(epochs)


# ---------------------------------------------------------------------------
# Raw format, instrument and epoch annotations
# ---------------------------------------------------------------------------

#: One plane recorded as TIFF files, grouped into epochs by file stem.
RAW_FORMAT_TIFF_STACK = "tiff_stack"
#: The AIND mesoscope layout: ``*platform.json``, ``*timeseries.tiff``, ...
RAW_FORMAT_MESOSCOPE = "mesoscope_aind"
#: Every raw format the pipeline converts.
RAW_FORMATS = (RAW_FORMAT_TIFF_STACK, RAW_FORMAT_MESOSCOPE)

# AIND conventions these are derived from for v1 and v2 documents.
_AIND_TIFF_STACK_RIG = "Bergamo"
_AIND_MESOSCOPE_RIG = "MESO"
_AIND_PHOTOSTIM_STIMULUS = "2p photostimulation"
_AIND_REFERENCE_STIMULUS = "single neuron BCI conditioning"


def _raw_format_from_instrument_id(
    instrument_id: Optional[str],
) -> Optional[str]:
    """Derive the raw format from an AIND instrument id.

    Parameters
    ----------
    instrument_id : str or None
        v1 ``rig_id`` or v2 ``instrument_id``.

    Returns
    -------
    str or None
        ``tiff_stack`` for a Bergamo rig, ``mesoscope_aind`` for a mesoscope,
        ``None`` otherwise.
    """
    if not instrument_id:
        return None
    if _AIND_TIFF_STACK_RIG in instrument_id:
        return RAW_FORMAT_TIFF_STACK
    if _AIND_MESOSCOPE_RIG in instrument_id.upper():
        return RAW_FORMAT_MESOSCOPE
    return None


def _aind_epoch_label(
    tiff_stem: Optional[str], stimulus_name: Optional[str]
) -> Optional[str]:
    """Name an AIND epoch from its Bergamo TIFF stem.

    Parameters
    ----------
    tiff_stem : str or None
        The epoch's TIFF stem.
    stimulus_name : str or None
        The epoch's stimulus name, used when it has no stem.

    Returns
    -------
    str or None
        ``BCI``, ``photostim`` or ``photostim_post`` for the stems the
        Bergamo rig writes; the stem itself otherwise.
    """
    if not tiff_stem:
        return stimulus_name
    if "slm" in tiff_stem:
        return "photostim_post" if "post" in tiff_stem else "photostim"
    if "neuron" in tiff_stem:
        return "BCI"
    return tiff_stem


def _with_aind_epoch_annotations(
    records: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Add epoch annotations derived from AIND stimulus names.

    The reference is the first conditioning epoch carrying a TIFF stem.

    Parameters
    ----------
    records : list of dict
        Records from :func:`_epoch_records`.

    Returns
    -------
    list of dict
        The records with ``photostim``, ``reference`` and ``label`` added.
    """
    reference_found = False
    out: List[Dict[str, Any]] = []
    for record in records:
        name = record["stimulus_name"]
        is_reference = (
            not reference_found
            and name == _AIND_REFERENCE_STIMULUS
            and bool(record["tiff_stem"])
        )
        reference_found = reference_found or is_reference
        out.append(
            {
                **record,
                "photostim": name == _AIND_PHOTOSTIM_STIMULUS,
                "reference": is_reference,
                "label": _aind_epoch_label(record["tiff_stem"], name),
            }
        )
    return out


def _stated_flag(epoch: dict, key: str, default: bool, path: Path) -> bool:
    """Read a boolean epoch flag, refusing anything but a JSON boolean.

    Parameters
    ----------
    epoch : dict
        Raw minimal epoch dict.
    key : str
        The flag name.
    default : bool
        Value when the flag is absent.
    path : Path
        Core file, named in the error.

    Returns
    -------
    bool
        The flag.

    Raises
    ------
    ValueError
        If the flag is present and not a boolean.
    """
    value = epoch.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(
            f"Epoch {epoch.get('stimulus_name')!r} in {path.name}: {key} "
            f"must be true or false, got {value!r}."
        )
    return value


#: Keys a minimal epoch may carry; anything else is rejected as a typo.
_MINIMAL_EPOCH_KEYS = frozenset(
    {
        "stimulus_name",
        "start_time",
        "tiff_stem",
        "modalities",
        "photostim",
        "reference",
        "label",
    }
)


def _check_minimal_epoch(epoch: dict, path: Path) -> None:
    """Reject unknown keys and a non-string label in one minimal epoch.

    Parameters
    ----------
    epoch : dict
        Raw minimal epoch dict.
    path : Path
        Core file, named in the error.

    Raises
    ------
    ValueError
        If the epoch carries an unknown key or a label that is not a
        non-empty string.
    """
    name = epoch.get("stimulus_name")
    unknown = sorted(set(epoch) - _MINIMAL_EPOCH_KEYS)
    if unknown:
        raise ValueError(
            f"Epoch {name!r} in {path.name} has unknown keys {unknown}; "
            f"allowed keys are {sorted(_MINIMAL_EPOCH_KEYS)}."
        )
    label = epoch.get("label")
    if "label" in epoch and not (isinstance(label, str) and label):
        raise ValueError(
            f"Epoch {name!r} in {path.name}: label must be a non-empty "
            f"string, got {label!r}."
        )


def _check_minimal_epoch_set(
    records: List[Dict[str, Any]], raw_format: Optional[str], path: Path
) -> None:
    """Reject annotations that contradict each other across minimal epochs.

    Parameters
    ----------
    records : list of dict
        Annotated epoch records.
    raw_format : str or None
        The document's raw format.
    path : Path
        Core file, named in errors.

    Raises
    ------
    ValueError
        If an epoch is both photostim and reference, a reference epoch has no
        TIFF stem, two epochs share a TIFF stem, or a ``tiff_stack`` document
        has no reference epoch.
    """
    for r in records:
        if r["photostim"] and r["reference"]:
            raise ValueError(
                f"Epoch {r['stimulus_name']!r} in {path.name} is both "
                "photostim and reference."
            )
        if r["reference"] and not r["tiff_stem"]:
            raise ValueError(
                f"Reference epoch {r['stimulus_name']!r} in {path.name} has "
                "no tiff_stem."
            )
    stems = [r["tiff_stem"] for r in records if r["tiff_stem"]]
    duplicates = sorted({s for s in stems if stems.count(s) > 1})
    if duplicates:
        raise ValueError(
            f"Epochs in {path.name} share tiff_stem values {duplicates}."
        )
    if raw_format == RAW_FORMAT_TIFF_STACK and not any(
        r["reference"] for r in records
    ):
        raise ValueError(
            f"{path.name} is a tiff_stack document with no reference epoch."
        )


def _with_minimal_epoch_annotations(
    records: List[Dict[str, Any]],
    raw_epochs: List[dict],
    raw_format: Optional[str],
    path: Path,
) -> List[Dict[str, Any]]:
    """Add the epoch annotations a minimal document states, with defaults.

    ``photostim`` defaults to false and ``label`` to the stimulus name. When
    no epoch states ``reference``, every non-photostim epoch with a TIFF stem
    is a reference epoch.

    Parameters
    ----------
    records : list of dict
        Records from :func:`_epoch_records`.
    raw_epochs : list of dict
        The raw epochs, aligned with ``records``.
    raw_format : str or None
        The document's raw format.
    path : Path
        Core file, named in errors.

    Returns
    -------
    list of dict
        The records with ``photostim``, ``reference`` and ``label`` added.

    Raises
    ------
    ValueError
        If an epoch or the set of epochs fails :func:`_check_minimal_epoch`
        or :func:`_check_minimal_epoch_set`.
    """
    reference_stated = any("reference" in e for e in raw_epochs)
    out: List[Dict[str, Any]] = []
    for record, epoch in zip(records, raw_epochs):
        _check_minimal_epoch(epoch, path)
        photostim = _stated_flag(epoch, "photostim", False, path)
        reference = _stated_flag(
            epoch,
            "reference",
            not photostim
            and not reference_stated
            and bool(record["tiff_stem"]),
            path,
        )
        out.append(
            {
                **record,
                "photostim": photostim,
                "reference": reference,
                "label": epoch.get("label") or record["stimulus_name"],
            }
        )
    _check_minimal_epoch_set(out, raw_format, path)
    return out


# ---------------------------------------------------------------------------
# Frame layout
# ---------------------------------------------------------------------------

#: Keys a minimal ``frame_layout`` must carry; anything else is rejected.
_FRAME_LAYOUT_KEYS = frozenset({"frame_height", "frame_width", "strips"})
#: Keys each ``frame_layout`` strip must carry; anything else is rejected.
_STRIP_KEYS = frozenset({"row_start", "row_stop"})


@dataclass(frozen=True)
class PlaneStrip:
    """The rows of every raw frame that hold one plane.

    Attributes
    ----------
    fov_id : str
        Canonical id of the plane.
    row_start : int
        First row of the plane, inclusive.
    row_stop : int
        Row after the plane's last row, exclusive.
    """

    fov_id: str
    row_start: int
    row_stop: int

    @property
    def height(self) -> int:
        """Number of rows the plane spans."""
        return self.row_stop - self.row_start


@dataclass(frozen=True)
class FrameLayout:
    """Where each plane sits in a raw frame that holds several planes.

    Attributes
    ----------
    frame_height : int
        Rows in one raw frame, gaps between strips included.
    frame_width : int
        Columns in one raw frame; every plane spans all of them.
    strips : tuple of PlaneStrip
        One strip per plane, in the order of
        :meth:`CoreMetadata.get_fov_ids`.
    """

    frame_height: int
    frame_width: int
    strips: Tuple[PlaneStrip, ...]


def _check_keys(
    node: Any, allowed: frozenset, where: str, path: Path
) -> None:
    """Reject a layout node that is not a dict or has the wrong keys.

    Parameters
    ----------
    node : Any
        Raw node from the document.
    allowed : frozenset
        Keys the node must carry, and the only ones it may.
    where : str
        Name of the node, used in errors.
    path : Path
        Core file, named in errors.

    Raises
    ------
    ValueError
        If ``node`` is not a dict, or has unknown or missing keys.
    """
    if not isinstance(node, dict):
        raise ValueError(f"{where} in {path.name} must be an object.")
    unknown = sorted(set(node) - allowed)
    missing = sorted(allowed - set(node))
    if unknown or missing:
        raise ValueError(
            f"{where} in {path.name} has unknown keys {unknown} and missing "
            f"keys {missing}; its keys are {sorted(allowed)}."
        )


def _layout_int(value: Any, where: str, path: Path, minimum: int) -> int:
    """Read an integer layout value of at least ``minimum``.

    Rows are positions, so unlike other numeric fields a string or a
    fraction is refused rather than coerced.

    Parameters
    ----------
    value : Any
        Raw value.
    where : str
        Name of the value, used in errors.
    path : Path
        Core file, named in errors.
    minimum : int
        Smallest allowed value.

    Returns
    -------
    int
        The value.

    Raises
    ------
    ValueError
        If ``value`` is not an integer of at least ``minimum``.
    """
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < minimum
    ):
        raise ValueError(
            f"{where} in {path.name} must be an integer of at least "
            f"{minimum}, got {value!r}."
        )
    return value


def _strip_rows(
    strip: Any, index: int, frame_height: int, path: Path
) -> Tuple[int, int]:
    """Read one ``frame_layout`` strip's row range.

    Parameters
    ----------
    strip : Any
        Raw strip node.
    index : int
        Position of the strip in ``strips``, used in errors.
    frame_height : int
        Rows in one raw frame.
    path : Path
        Core file, named in errors.

    Returns
    -------
    tuple of (int, int)
        ``(row_start, row_stop)``.

    Raises
    ------
    ValueError
        If the strip has the wrong keys or its rows fall outside the frame.
    """
    where = f"frame_layout strip {index}"
    _check_keys(strip, _STRIP_KEYS, where, path)
    start = _layout_int(strip["row_start"], f"{where} row_start", path, 0)
    stop = _layout_int(strip["row_stop"], f"{where} row_stop", path, 1)
    if not start < stop <= frame_height:
        raise ValueError(
            f"{where} in {path.name} spans rows {start} to {stop}; it needs "
            f"row_start < row_stop <= frame_height ({frame_height})."
        )
    return start, stop


def _check_no_overlap(rows: List[Tuple[int, int]], path: Path) -> None:
    """Reject strips that share rows.

    Parameters
    ----------
    rows : list of (int, int)
        ``(row_start, row_stop)`` per strip.
    path : Path
        Core file, named in errors.

    Raises
    ------
    ValueError
        If two strips overlap.
    """
    ordered = sorted(rows)
    for (start_a, stop_a), (start_b, stop_b) in zip(ordered, ordered[1:]):
        if start_b < stop_a:
            raise ValueError(
                f"frame_layout strips in {path.name} overlap: rows "
                f"{start_a} to {stop_a} and {start_b} to {stop_b}."
            )


def _layout_rows(
    layout: Any, path: Path
) -> Tuple[int, int, List[Tuple[int, int]]]:
    """Validate a minimal ``frame_layout`` block.

    Parameters
    ----------
    layout : Any
        Raw ``frame_layout`` node.
    path : Path
        Core file, named in errors.

    Returns
    -------
    tuple
        ``(frame_height, frame_width, rows)``, with ``rows`` one
        ``(row_start, row_stop)`` per strip in document order.

    Raises
    ------
    ValueError
        If the block has the wrong keys, a dimension is not a positive
        integer, ``strips`` is empty, or a strip is out of bounds or overlaps
        another.
    """
    _check_keys(layout, _FRAME_LAYOUT_KEYS, "frame_layout", path)
    height = _layout_int(
        layout["frame_height"], "frame_layout frame_height", path, 1
    )
    width = _layout_int(
        layout["frame_width"], "frame_layout frame_width", path, 1
    )
    strips = layout["strips"]
    if not isinstance(strips, list) or not strips:
        raise ValueError(
            f"frame_layout strips in {path.name} must be a non-empty list."
        )
    rows = [
        _strip_rows(strip, index, height, path)
        for index, strip in enumerate(strips)
    ]
    _check_no_overlap(rows, path)
    return height, width, rows


def _plane_strip_indices(
    planes: List[dict], n_strips: int, path: Path
) -> List[int]:
    """Each plane's strip index, in document order.

    A plane without a ``strip`` key takes the strip at its own position.

    Parameters
    ----------
    planes : list of dict
        Raw ``planes`` entries.
    n_strips : int
        Number of strips in the layout.
    path : Path
        Core file, named in errors.

    Returns
    -------
    list of int
        Strip index per plane.

    Raises
    ------
    ValueError
        If the plane and strip counts differ, or the indices do not name
        every strip exactly once.
    """
    if len(planes) != n_strips:
        raise ValueError(
            f"{path.name} lists {len(planes)} planes but its frame_layout "
            f"has {n_strips} strips; each plane needs one strip."
        )
    indices = [
        _layout_int(
            plane.get("strip", position), f"plane {position} strip", path, 0
        )
        for position, plane in enumerate(planes)
    ]
    if sorted(indices) != list(range(n_strips)):
        raise ValueError(
            f"Plane strip indices {indices} in {path.name} must name each of "
            f"the {n_strips} frame_layout strips exactly once."
        )
    return indices


def _check_plane_shape(
    record: Dict[str, Any], rows: Tuple[int, int], width: int, path: Path
) -> None:
    """Reject a plane whose stated size disagrees with its strip.

    Parameters
    ----------
    record : dict
        The plane's record from :func:`_plane_records_minimal`.
    rows : tuple of (int, int)
        The plane's ``(row_start, row_stop)``.
    width : int
        Columns in one raw frame.
    path : Path
        Core file, named in errors.

    Raises
    ------
    ValueError
        If the plane states a height or width its strip does not have.
    """
    expected = {"height": rows[1] - rows[0], "width": width}
    for key, value in expected.items():
        stated = record[key]
        if stated is not None and stated != value:
            raise ValueError(
                f"Plane {record['plane_index']} in {path.name} states "
                f"{key} {stated} but its frame_layout strip gives {value}."
            )


def _frame_layout_minimal(blob: dict, path: Path) -> Optional[FrameLayout]:
    """The frame layout a minimal ``metadata.json`` states.

    Parameters
    ----------
    blob : dict
        Raw ``metadata.json`` dict.
    path : Path
        Core file, named in errors.

    Returns
    -------
    FrameLayout or None
        The validated layout, or ``None`` when the document states none.

    Raises
    ------
    ValueError
        If the layout is invalid, does not give each plane one strip, two
        planes share a ``plane_index``, or a plane's stated size disagrees
        with its strip.
    """
    if blob.get("frame_layout") is None:
        return None
    height, width, rows = _layout_rows(blob["frame_layout"], path)
    planes = blob.get("planes") or []
    indices = _plane_strip_indices(planes, len(rows), path)
    records = _plane_records_minimal(blob)
    plane_indices = [r["plane_index"] for r in records]
    if len(set(plane_indices)) != len(plane_indices):
        raise ValueError(
            f"Planes in {path.name} share plane_index values "
            f"{plane_indices}; a frame_layout needs one plane per strip."
        )
    for record, index in zip(records, indices):
        _check_plane_shape(record, rows[index], width, path)
    order = sorted(range(len(records)), key=lambda p: plane_indices[p])
    fov_ids = build_fov_ids(_pairs_from_records(records))
    strips = tuple(
        PlaneStrip(fov_id, *rows[indices[position]])
        for fov_id, position in zip(fov_ids, order)
    )
    return FrameLayout(frame_height=height, frame_width=width, strips=strips)


# ---------------------------------------------------------------------------
# Session and subject fields
# ---------------------------------------------------------------------------

#: Fields an NWB file cannot be written without.
NWB_REQUIRED_FIELDS = ("frame_rate", "session_start_time", "planes")
#: Fields the full pipeline cannot run without.
PIPELINE_REQUIRED_FIELDS = NWB_REQUIRED_FIELDS + ("raw_format",)
#: Fields an NWB file records when present and omits otherwise.
NWB_OPTIONAL_FIELDS = (
    "subject_id",
    "dataset_name",
    "institution",
    "sex",
    "species",
    "date_of_birth",
    "genotype",
)
_SUBJECT_DETAIL_KEYS = ("sex", "species", "date_of_birth", "genotype")


def _name_of(value: Any) -> Optional[str]:
    """Return a value's name, whether it is a bare string or a named dict.

    Parameters
    ----------
    value : Any
        A string, a dict with a ``name`` key, or ``None``.

    Returns
    -------
    str or None
        The name, or ``None`` when absent.
    """
    if isinstance(value, dict):
        value = value.get("name")
    return None if value is None else str(value)


def _subject_details(node: Optional[dict]) -> Dict[str, Optional[str]]:
    """Read the subject detail fields from one dict.

    Parameters
    ----------
    node : dict or None
        The dict holding ``sex``, ``species``, ``date_of_birth`` and
        ``genotype``: a v1 ``subject.json``, the ``subject_details`` of a v2
        one, or the ``subject`` block of a minimal document.

    Returns
    -------
    dict
        One entry per key in ``_SUBJECT_DETAIL_KEYS``; ``None`` when absent.
    """
    node = node or {}
    return {key: _name_of(node.get(key)) for key in _SUBJECT_DETAIL_KEYS}


@dataclass(frozen=True)
class NwbRequirements:
    """Which NWB fields an input document is missing.

    Attributes
    ----------
    missing_required : tuple of str
        Entries of ``NWB_REQUIRED_FIELDS`` the document does not supply.
    missing_optional : tuple of str
        Entries of ``NWB_OPTIONAL_FIELDS`` the document does not supply.
    """

    missing_required: Tuple[str, ...]
    missing_optional: Tuple[str, ...]


# ---------------------------------------------------------------------------
# The public surface
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CoreMetadata:
    """A located core metadata document, and every read over it.

    Construct with :meth:`load`, or directly when the document is already in
    hand and there is no directory to search. Frozen but not hashable: it
    holds raw dicts.

    Attributes
    ----------
    core_path : Path
        Path to the located core metadata file.
    version : SchemaVersion
        Which schema the document is written in.
    core_raw : dict
        Raw core acquisition dict.
    input_dir : Path or None
        Directory the document was found under, named in error messages.
    platform_raw : dict or None
        Raw ``platform.json`` dict, or ``None`` when absent.
    subject_raw : dict or None
        Raw ``subject.json`` dict, or ``None`` when absent.
    data_description_raw : dict or None
        Raw ``data_description.json`` dict, or ``None`` when absent.
    """

    core_path: Path
    version: SchemaVersion
    core_raw: dict
    input_dir: Optional[Path] = None
    platform_raw: Optional[dict] = None
    subject_raw: Optional[dict] = None
    data_description_raw: Optional[dict] = None

    def __post_init__(self) -> None:
        """Coerce ``version`` to a :class:`SchemaVersion`.

        The one place an unrecognised version is rejected, which is what
        lets each method dispatch exhaustively. Coercing rather than checking
        lets a caller pass the plain string it already has.

        Raises
        ------
        ValueError
            If ``version`` is not a recognised schema version. Raised by
            :class:`SchemaVersion` itself.
        """
        object.__setattr__(self, "version", SchemaVersion(self.version))

    @classmethod
    def load(cls, input_dir: Path) -> "CoreMetadata":
        """Locate the core file under ``input_dir`` and load its siblings.

        Parameters
        ----------
        input_dir : Path
            Directory searched recursively for the metadata files.

        Returns
        -------
        CoreMetadata
            The located document and its optional siblings.

        Raises
        ------
        FileNotFoundError
            If no core file is present.
        ValueError
            If both v1 and v2 core files are present, or if a
            ``metadata.json`` turns out to be a whole-record export.
        """
        input_dir = Path(input_dir)
        core_path = io.find_core_file(input_dir)
        core_raw = io.load_json(core_path)
        if core_path.name == io.MINIMAL_CORE_FILE:
            io.reject_whole_record(core_raw)
        return cls(
            core_path=core_path,
            version=io.detect_schema_version(core_path),
            core_raw=core_raw,
            input_dir=input_dir,
            platform_raw=io.load_optional(input_dir, PLATFORM_FILE),
            subject_raw=io.load_optional(input_dir, io.SUBJECT_FILE),
            data_description_raw=io.load_optional(
                input_dir, io.DATA_DESCRIPTION_FILE
            ),
        )

    def get_frame_rate(
        self,
        *,
        cli_override: Optional[float] = None,
        required: bool = True,
    ) -> Optional[float]:
        """Frame rate in Hz, from the core file then ``platform.json``.

        The fallback ladder lives here so the whole fleet fails with one
        message rather than one reinvented per repo.

        Parameters
        ----------
        cli_override : float, optional
            Operator-supplied frame rate, used only when the metadata
            provides none.
        required : bool, optional
            Raise when nothing supplies a frame rate instead of returning
            ``None``.

        Returns
        -------
        float or None
            The frame rate in Hz, or ``None`` when unavailable and not
            ``required``.

        Raises
        ------
        ValueError
            If ``required`` and no source supplies one.
        """
        if self.version is SchemaVersion.V1:
            rate = _frame_rate_v1(self.core_raw)
        elif self.version is SchemaVersion.V2:
            rate = _frame_rate_v2(self.core_raw)
        else:
            rate = _frame_rate_minimal(self.core_raw)
        if rate is None and self.platform_raw is not None:
            rate = _frame_rate_platform(self.platform_raw)
        if rate is None and cli_override is not None:
            logger.warning("Using CLI fallback frame rate: %s", cli_override)
            rate = cli_override
        if rate is None and required:
            raise ValueError(
                f"No frame rate found in {self.core_path.name} (schema "
                f"{self.version}) or {PLATFORM_FILE} under "
                f"{self.input_dir or 'the input directory'}, and no CLI "
                "override was supplied."
            )
        return None if rate is None else float(rate)

    def get_instrument_id(self, *, required: bool = False) -> Optional[str]:
        """Instrument/rig identifier (v1 ``rig_id``, else ``instrument_id``).

        Parameters
        ----------
        required : bool, optional
            Raise when the id is missing instead of returning
            ``None``. Capsules that cannot proceed without it pass ``True``.

        Returns
        -------
        str or None
            The instrument id, or ``None`` if absent and not ``required``.

        Raises
        ------
        ValueError
            If ``required`` and the id is missing.
        """
        key = "rig_id" if self.version is SchemaVersion.V1 else "instrument_id"
        if required:
            value = require(self.core_raw, key, self.core_path)
        else:
            value = self.core_raw.get(key)
        return None if value is None else str(value)

    def get_subject_id(self) -> Optional[str]:
        """Subject id; the core document is canonical.

        Returns
        -------
        str or None
            The subject id, or ``None`` if no source provides one.
        """
        return _subject_id(self.core_raw, self.subject_raw)

    def get_dataset_name(self) -> Optional[str]:
        """Dataset name; ``data_description.json`` is canonical.

        Returns
        -------
        str or None
            The dataset name, or ``None`` if no source provides one.
        """
        return _dataset_name(self.data_description_raw, self.core_raw)

    def get_plane_records(self) -> List[Dict[str, Any]]:
        """Per-plane records as plain dicts.

        Plain dicts rather than a dataclass, so a new per-plane field is an
        additive change to one reader instead of a change to a shared type
        plus every version's construction of it.

        Returns
        -------
        list of dict
            Unsorted unique records, keyed ``plane_index``, ``structure``,
            ``depth``, ``depth_unit``, ``coupled_plane_index``,
            ``channel_name``, ``scale_factor``, ``scale_factor_unit``,
            ``um_per_pixel``, ``width``, ``height``. ``channel_name`` is the
            imaging channel of the plane's image; v1 sessions record none.
            ``coupled_plane_index`` is passed through as recorded: the
            coupled pair's index in v1, the partner plane's
            ``plane_index`` in v2.
            Pair them with canonical ids by sorting on ``plane_index`` and
            zipping against :meth:`get_fov_ids`.

        Raises
        ------
        ValueError
            If repeated records for one physical plane conflict.
        """
        if self.version is SchemaVersion.V1:
            records = _plane_records_v1(self.core_raw)
        elif self.version is SchemaVersion.V2:
            records = _plane_records_v2(self.core_raw)
        else:
            records = _plane_records_minimal(self.core_raw)
        return _deduplicate_plane_records(records)

    def get_fov_ids(self) -> Tuple[str, ...]:
        """Canonical plane ids, ordered by plane index.

        The ids name output folders, so they must be identical across every
        capsule reading the same input.

        Returns
        -------
        tuple of str
            One id per plane; empty when the document lists no planes.
        """
        return build_fov_ids(_pairs_from_records(self.get_plane_records()))

    def get_um_per_pixel(self) -> Optional[float]:
        """Micrometres per pixel for the acquisition.

        Read from the lowest-indexed plane, since the value is a property of
        the optical path and every plane of one acquisition shares it.

        Returns
        -------
        float or None
            Micrometres per pixel, or ``None`` when the document declares no
            scale or declares it in a unit that cannot be converted. A caller
            computing with the value should refuse to default rather than
            assume 1.0.
        """
        records = self.get_plane_records()
        for record in sorted(records, key=lambda r: r["plane_index"]):
            if record["um_per_pixel"] is not None:
                return record["um_per_pixel"]
        return None

    def get_excitation_wavelength(self) -> Optional[float]:
        """Excitation wavelength in nm.

        Returns
        -------
        float or None
            The wavelength, or ``None`` when no light source declares one.
        """
        if self.version is SchemaVersion.V1:
            return _excitation_wavelength_v1(self.core_raw)
        if self.version is SchemaVersion.V2:
            return _excitation_wavelength_v2(self.core_raw)
        return _as_float(self.core_raw.get("excitation_nm"))

    def get_emission_wavelength(self) -> Optional[float]:
        """Emission wavelength in nm.

        v1 has no per-channel emission wavelength, so this is ``None`` for v1
        input and a caller keeps whatever placeholder it used before.

        Returns
        -------
        float or None
            The wavelength, or ``None`` when unavailable.
        """
        if self.version is SchemaVersion.V1:
            return None
        if self.version is SchemaVersion.MINIMAL:
            return _as_float(self.core_raw.get("emission_nm"))
        for config in _imaging_configs_v2(self.core_raw):
            for channel in config.get("channels") or []:
                wavelength = _as_float(channel.get("emission_wavelength"))
                if wavelength is not None:
                    return wavelength
        return None

    def get_epoch_records(self) -> List[Dict[str, Any]]:
        """Stimulus epochs as plain dicts, in the order recorded.

        A minimal document states each epoch's annotations; v1 and v2
        annotations are derived from AIND stimulus names and TIFF stems.

        Returns
        -------
        list of dict
            One record per epoch, keyed ``stimulus_name``, ``start_time``,
            ``tiff_stem``, ``modalities``, ``photostim`` (photostimulation,
            left out of segmentation), ``reference`` (frames that form the
            registration reference) and ``label`` (the NWB epoch name).

        Raises
        ------
        ValueError
            If a minimal document's epochs are invalid: an unknown key, a
            ``photostim`` or ``reference`` that is not a boolean, a label that
            is not a non-empty string, an epoch both photostim and reference,
            a reference epoch with no TIFF stem, a shared TIFF stem, or a
            ``tiff_stack`` document with no reference epoch.
        """
        records = _epoch_records(self.core_raw)
        if self.version is SchemaVersion.MINIMAL:
            return _with_minimal_epoch_annotations(
                records,
                _raw_epochs(self.core_raw),
                self.get_raw_format(),
                self.core_path,
            )
        return _with_aind_epoch_annotations(records)

    def get_raw_format(self, *, required: bool = False) -> Optional[str]:
        """The raw movie layout, one of :data:`RAW_FORMATS`.

        A minimal document states ``raw_format``; otherwise it is derived from
        the AIND instrument id.

        Parameters
        ----------
        required : bool, optional
            Raise when no format is stated or derivable instead of returning
            ``None``.

        Returns
        -------
        str or None
            The raw format, or ``None`` when unknown and not ``required``.

        Raises
        ------
        ValueError
            If a stated format is not in :data:`RAW_FORMATS`, or if
            ``required`` and none is known.
        """
        stated = None
        if self.version is SchemaVersion.MINIMAL:
            stated = self.core_raw.get("raw_format")
        if stated is not None and stated not in RAW_FORMATS:
            raise ValueError(
                f"raw_format {stated!r} in {self.core_path.name} is not one "
                f"of {RAW_FORMATS}."
            )
        instrument_id = self.get_instrument_id()
        value = stated or _raw_format_from_instrument_id(instrument_id)
        if value is None and required:
            v1 = self.version is SchemaVersion.V1
            key = "rig_id" if v1 else "instrument_id"
            raise ValueError(
                f"{self.core_path.name} states no raw_format and its {key} "
                f"{instrument_id!r} names no known AIND rig. A metadata.json "
                f"states one of {RAW_FORMATS}."
            )
        return value

    def get_frame_layout(self) -> Optional[FrameLayout]:
        """Where each plane sits in a raw frame that holds several planes.

        Only a minimal ``tiff_stack`` document states a layout: its
        ``frame_layout`` block gives the frame size and each strip's rows,
        and each plane names its strip with ``strip``, defaulting to its
        position in ``planes``.

        Returns
        -------
        FrameLayout or None
            The validated layout, or ``None`` when none is stated.

        Raises
        ------
        ValueError
            If the layout is invalid, does not give each plane exactly one
            strip, disagrees with a plane's stated size, or is stated in a
            document whose raw format is not ``tiff_stack``.
        """
        if self.version is not SchemaVersion.MINIMAL:
            return None
        layout = _frame_layout_minimal(self.core_raw, self.core_path)
        if layout is not None and (
            self.get_raw_format() != RAW_FORMAT_TIFF_STACK
        ):
            raise ValueError(
                f"{self.core_path.name} states a frame_layout, which applies "
                f"only to raw_format {RAW_FORMAT_TIFF_STACK!r}."
            )
        return layout

    def get_instrument(self) -> Dict[str, Optional[str]]:
        """The microscope's name, manufacturer and description.

        A minimal document states these in an optional ``instrument`` block,
        whose ``name`` defaults to ``instrument_id``. v1 and v2 documents
        carry only the instrument id, so their manufacturer and description
        are ``None``.

        Returns
        -------
        dict
            Keyed ``name``, ``manufacturer`` and ``description``; each value
            is ``None`` when unknown.
        """
        instrument_id = self.get_instrument_id()
        if self.version is SchemaVersion.MINIMAL:
            block = self.core_raw.get("instrument") or {}
            return {
                "name": _name_of(block.get("name")) or instrument_id,
                "manufacturer": _name_of(block.get("manufacturer")),
                "description": _name_of(block.get("description")),
            }
        return {
            "name": instrument_id,
            "manufacturer": None,
            "description": None,
        }

    def get_session_start_time(self) -> Optional[str]:
        """Session start time as recorded, an ISO 8601 string.

        A minimal document without ``session_start_time`` uses the start time
        of its first epoch.

        Returns
        -------
        str or None
            The start time, or ``None`` when no source provides one.
        """
        if self.version is SchemaVersion.V1:
            value = self.core_raw.get("session_start_time")
        elif self.version is SchemaVersion.V2:
            value = self.core_raw.get("acquisition_start_time")
        else:
            value = self.core_raw.get("session_start_time")
            if value is None:
                epochs = self.get_epoch_records()
                value = epochs[0]["start_time"] if epochs else None
        return None if value is None else str(value)

    def get_subject_details(self) -> Dict[str, Optional[str]]:
        """Subject sex, species, date of birth and genotype.

        Read from ``subject.json`` for v1 and v2, and from the ``subject``
        block of a minimal document.

        Returns
        -------
        dict
            Keyed ``sex``, ``species``, ``date_of_birth`` and ``genotype``;
            each value is ``None`` when absent.
        """
        if self.version is SchemaVersion.MINIMAL:
            return _subject_details(self.core_raw.get("subject"))
        if self.version is SchemaVersion.V2:
            return _subject_details(
                (self.subject_raw or {}).get("subject_details")
            )
        return _subject_details(self.subject_raw)

    def get_institution(self) -> Optional[str]:
        """Institution name.

        Read from ``data_description.json``, falling back to an
        ``institution`` key on the core dict, which is how a minimal document
        supplies it.

        Returns
        -------
        str or None
            The institution name, or ``None`` when no source provides one.
        """
        value = (self.data_description_raw or {}).get("institution")
        if value is None:
            value = self.core_raw.get("institution")
        return _name_of(value)

    def check_pipeline_requirements(self) -> Tuple[str, ...]:
        """Report which fields the full pipeline needs that are missing.

        Applies to every input version.

        Returns
        -------
        tuple of str
            Entries of ``PIPELINE_REQUIRED_FIELDS`` this document does not
            supply, in declaration order.
        """
        missing = set(self.check_nwb_requirements().missing_required)
        if self.get_raw_format() is None:
            missing.add("raw_format")
        return tuple(f for f in PIPELINE_REQUIRED_FIELDS if f in missing)

    def check_nwb_requirements(self) -> NwbRequirements:
        """Report which NWB fields this document does not supply.

        Returns
        -------
        NwbRequirements
            The missing required and optional fields, in declaration order.
        """
        present = {
            "frame_rate": self.get_frame_rate(required=False),
            "session_start_time": self.get_session_start_time(),
            "planes": self.get_plane_records() or None,
            "subject_id": self.get_subject_id(),
            "dataset_name": self.get_dataset_name(),
            "institution": self.get_institution(),
            **self.get_subject_details(),
        }
        return NwbRequirements(
            missing_required=tuple(
                f for f in NWB_REQUIRED_FIELDS if present[f] is None
            ),
            missing_optional=tuple(
                f for f in NWB_OPTIONAL_FIELDS if present[f] is None
            ),
        )
