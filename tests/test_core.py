"""Tests for aind_pophys_metadata.core."""

import dataclasses
import json
import logging
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional

from aind_data_schema.components.configs import (
    ImagingConfig,
    LaserConfig,
    PlanarImage,
    PlanarImageStack,
)
from aind_data_schema.components.coordinates import Scale

from aind_pophys_metadata import core, io
from aind_pophys_metadata.core import CoreMetadata

_IMAGING = io.object_type_value(ImagingConfig)
_PLANAR = io.object_type_value(PlanarImage)
_STACK = io.object_type_value(PlanarImageStack)
_SCALE = io.object_type_value(Scale)
_LASER = io.object_type_value(LaserConfig)

UNKNOWN_VERSION = "v3"


def _v1_session(
    frame_rate: Optional[float] = None,
    fovs: Optional[List[dict]] = None,
) -> dict:
    """Build a minimal v1 session dict with one data stream.

    Parameters
    ----------
    frame_rate : float, optional
        Frame rate declared by the single default FOV.
    fovs : list of dict, optional
        Explicit ``ophys_fovs`` entries, replacing the default FOV.

    Returns
    -------
    dict
        A raw ``session.json`` dict.
    """
    fov = {}
    if frame_rate is not None:
        fov["frame_rate"] = frame_rate
    return {"data_streams": [{"ophys_fovs": fovs or [fov]}]}


def _v2_acquisition(
    frame_rate: Optional[float] = None,
    planes: Optional[List[dict]] = None,
) -> dict:
    """Build a minimal v2 acquisition dict with one imaging config.

    Parameters
    ----------
    frame_rate : float, optional
        Frame rate declared by the imaging config's sampling strategy.
    planes : list of dict, optional
        Raw ``planes`` entries of the single planar image.

    Returns
    -------
    dict
        A raw ``acquisition.json`` dict.
    """
    sampling = {}
    if frame_rate is not None:
        sampling["frame_rate"] = frame_rate
    image = {"object_type": _PLANAR, "planes": planes or []}
    config = {
        "object_type": _IMAGING,
        "sampling_strategy": sampling,
        "images": [image],
    }
    return {"data_streams": [{"configurations": [config]}]}


def _v2_from_images(
    images: List[dict],
    coordinate_system: Optional[dict] = None,
    channels: Optional[List[dict]] = None,
) -> dict:
    """Build a v2 acquisition around explicit image and channel dicts.

    Parameters
    ----------
    images : list of dict
        Raw ``ImagingConfig.images`` entries.
    coordinate_system : dict, optional
        Raw ``ImagingConfig.coordinate_system`` dict.
    channels : list of dict, optional
        Raw ``ImagingConfig.channels`` entries.

    Returns
    -------
    dict
        A raw ``acquisition.json`` dict with one imaging config.
    """
    config: Dict[str, Any] = {
        "object_type": _IMAGING,
        "images": images,
        "channels": channels or [],
    }
    if coordinate_system is not None:
        config["coordinate_system"] = coordinate_system
    return {"data_streams": [{"configurations": [config]}]}


def _planar_image(
    planes: List[dict],
    dimensions: Optional[List[float]] = None,
    transform: Optional[List[dict]] = None,
    dimensions_unit: Optional[str] = None,
) -> dict:
    """Build a raw v2 ``PlanarImage`` dict.

    Parameters
    ----------
    planes : list of dict
        Raw ``planes`` entries.
    dimensions : list of float, optional
        ``dimensions.scale`` list (the image's pixel dimensions).
    transform : list of dict, optional
        Raw ``image_to_acquisition_transform`` list.
    dimensions_unit : str, optional
        Unit the image declares for its dimensions.

    Returns
    -------
    dict
        The raw image dict.
    """
    image: Dict[str, Any] = {"object_type": _PLANAR, "planes": planes}
    if dimensions is not None:
        image["dimensions"] = {"scale": dimensions}
    if transform is not None:
        image["image_to_acquisition_transform"] = transform
    if dimensions_unit is not None:
        image["dimensions_unit"] = dimensions_unit
    return image


def _scale_transform(*components: float) -> dict:
    """Build a raw v2 ``Scale`` transform entry.

    Parameters
    ----------
    *components : float
        Per-axis scale components.

    Returns
    -------
    dict
        The raw transform dict.
    """
    return {"object_type": _SCALE, "scale": list(components)}


def _direct(
    version: str,
    core_raw: dict,
    platform_raw: Optional[dict] = None,
    name: str = "acquisition.json",
) -> CoreMetadata:
    """Construct a :class:`CoreMetadata` from a bare document.

    Direct construction is a supported entry point for a caller holding a
    document and no directory (a DocDB record, a fixture).

    Parameters
    ----------
    version : str
        Schema version token the object should carry.
    core_raw : dict
        Raw core document.
    platform_raw : dict, optional
        Raw ``platform.json`` dict.
    name : str, optional
        File name to record as the core path.

    Returns
    -------
    CoreMetadata
        The constructed object.
    """
    return CoreMetadata(
        core_path=Path("/data") / name,
        version=version,
        core_raw=core_raw,
        input_dir=Path("/data"),
        platform_raw=platform_raw,
    )


class _CoreFileCase(unittest.TestCase):
    """Base case that loads method input through the real file path."""

    def setUp(self) -> None:
        """Create a temp input directory."""
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def load(self, name: str, blob: dict) -> CoreMetadata:
        """Write a core file into the input dir and load it.

        Parameters
        ----------
        name : str
            Core file name, which is the authoritative version signal.
        blob : dict
            Document to write.

        Returns
        -------
        CoreMetadata
            The loaded core metadata.
        """
        (self.root / name).write_text(json.dumps(blob))
        return CoreMetadata.load(self.root)


class TestLoad(_CoreFileCase):
    """The find-core-file / detect-version / load-siblings preamble."""

    def _write(self, name: str, blob: dict) -> None:
        """Write a metadata file into the temp directory.

        Parameters
        ----------
        name : str
            File name.
        blob : dict
            Document to write.
        """
        (self.root / name).write_text(json.dumps(blob))

    def test_loads_v2_core_and_all_siblings(self) -> None:
        """Every optional sibling present is loaded."""
        self._write(io.V2_CORE_FILE, {"instrument_id": "MESO.1"})
        self._write(io.PLATFORM_FILE, {"imaging_plane_groups": []})
        self._write(io.SUBJECT_FILE, {"subject_id": "123"})
        self._write(io.DATA_DESCRIPTION_FILE, {"name": "ds"})
        loaded = CoreMetadata.load(self.root)
        self.assertEqual(loaded.version, io.SCHEMA_V2)
        self.assertEqual(loaded.core_path.name, io.V2_CORE_FILE)
        self.assertEqual(loaded.core_raw["instrument_id"], "MESO.1")
        self.assertEqual(loaded.subject_raw["subject_id"], "123")
        self.assertEqual(loaded.data_description_raw["name"], "ds")
        self.assertEqual(loaded.input_dir, self.root)
        self.assertIsNotNone(loaded.platform_raw)

    def test_absent_siblings_are_none(self) -> None:
        """A v1 asset with no siblings still loads."""
        loaded = self.load(io.V1_CORE_FILE, {"rig_id": "rig"})
        self.assertEqual(loaded.version, io.SCHEMA_V1)
        self.assertIsNone(loaded.platform_raw)
        self.assertIsNone(loaded.subject_raw)
        self.assertIsNone(loaded.data_description_raw)

    def test_reads_a_minimal_document(self) -> None:
        """metadata.json is detected as the minimal schema version."""
        loaded = self.load(io.MINIMAL_CORE_FILE, {"instrument_id": "MESO.1"})
        self.assertEqual(loaded.version, io.SCHEMA_MINIMAL)
        self.assertEqual(loaded.core_raw["instrument_id"], "MESO.1")

    def test_rejects_a_whole_record_export(self) -> None:
        """A metadata.json carrying a nested core document raises.

        The whole-record export shares the minimal document's filename, and
        reading it as a minimal document would find no fields rather than
        failing.
        """
        with self.assertRaises(ValueError) as ctx:
            self.load(
                io.MINIMAL_CORE_FILE, {"acquisition": {"instrument_id": "M"}}
            )
        self.assertIn("whole-record", str(ctx.exception))
        self.assertIn("acquisition.json", str(ctx.exception))

    def test_a_core_file_is_not_checked_for_nesting(self) -> None:
        """The whole-record guard applies to metadata.json only."""
        loaded = self.load(io.V2_CORE_FILE, {"acquisition": {"a": 1}})
        self.assertEqual(loaded.version, io.SCHEMA_V2)

    def test_missing_core_file_raises(self) -> None:
        """An input directory with no core file fails loudly."""
        with self.assertRaises(FileNotFoundError):
            CoreMetadata.load(self.root)

    def test_is_frozen(self) -> None:
        """The result is immutable; callers spread rather than mutate."""
        loaded = self.load(io.V1_CORE_FILE, {})
        with self.assertRaises(dataclasses.FrozenInstanceError):
            loaded.version = io.SCHEMA_V2

    def test_direct_construction_needs_no_directory(self) -> None:
        """A caller holding only a document can still read fields."""
        held = CoreMetadata(
            core_path=Path("acquisition.json"),
            version=io.SCHEMA_V2,
            core_raw=_v2_acquisition(30.0),
        )
        self.assertIsNone(held.input_dir)
        self.assertEqual(held.get_frame_rate(), 30.0)


class TestFrameRate(unittest.TestCase):
    """Per-version frame-rate readers."""

    def test_v1(self) -> None:
        """v1 frame rate comes from the first ophys_fov."""
        self.assertEqual(core._frame_rate_v1(_v1_session(11.0)), 11.0)

    def test_v1_none(self) -> None:
        """v1 returns None when no FOV declares a frame rate."""
        self.assertIsNone(core._frame_rate_v1(_v1_session()))
        self.assertIsNone(core._frame_rate_v1({}))

    def test_v2(self) -> None:
        """v2 frame rate comes from the imaging config sampling strategy."""
        self.assertEqual(core._frame_rate_v2(_v2_acquisition(9.5)), 9.5)

    def test_v2_none(self) -> None:
        """v2 returns None when sampling strategy omits frame rate."""
        self.assertIsNone(core._frame_rate_v2(_v2_acquisition()))

    def test_v2_ignores_non_imaging_config(self) -> None:
        """A non-imaging configuration is skipped."""
        acq = {"data_streams": [{"configurations": [{"object_type": "x"}]}]}
        self.assertIsNone(core._frame_rate_v2(acq))

    def test_platform(self) -> None:
        """platform.json frame rate comes from imaging_plane_groups."""
        platform = {
            "imaging_plane_groups": [{"acquisition_framerate_Hz": 7.0}]
        }
        self.assertEqual(core._frame_rate_platform(platform), 7.0)
        self.assertIsNone(core._frame_rate_platform({}))

    def test_minimal_coerces(self) -> None:
        """The key is read and coerced from v1-style strings."""
        self.assertEqual(
            core._frame_rate_minimal({"frame_rate": "12.5"}), 12.5
        )

    def test_minimal_absent(self) -> None:
        """A document without the key yields None."""
        self.assertIsNone(core._frame_rate_minimal({}))


class TestGetFrameRate(_CoreFileCase):
    """The one frame-rate method: fallback ladder, override and raise."""

    def test_metadata_wins(self) -> None:
        """A frame rate in the core file is used as-is."""
        loaded = self.load(io.V1_CORE_FILE, _v1_session(30.0))
        self.assertEqual(loaded.get_frame_rate(), 30.0)

    def test_each_version_reads_its_own_layout(self) -> None:
        """The same method covers all three document shapes."""
        self.assertEqual(
            _direct(io.SCHEMA_V1, _v1_session(3.0)).get_frame_rate(), 3.0
        )
        self.assertEqual(
            _direct(io.SCHEMA_V2, _v2_acquisition(4.0)).get_frame_rate(), 4.0
        )
        self.assertEqual(
            _direct(io.SCHEMA_MINIMAL, {"frame_rate": 6.0}).get_frame_rate(),
            6.0,
        )

    def test_minimal_through_load(self) -> None:
        """A real metadata.json on disk dispatches to the minimal reader."""
        loaded = self.load(io.MINIMAL_CORE_FILE, {"frame_rate": 6.0})
        self.assertEqual(loaded.version, io.SCHEMA_MINIMAL)
        self.assertEqual(loaded.get_frame_rate(), 6.0)

    def test_platform_fallback(self) -> None:
        """platform.json supplies the rate when the core file omits it."""
        platform = {"imaging_plane_groups": [{"acquisition_framerate_Hz": 9}]}
        loaded = _direct(io.SCHEMA_V1, _v1_session(), platform)
        self.assertEqual(loaded.get_frame_rate(), 9.0)

    def test_platform_fallback_is_version_independent(self) -> None:
        """The minimal document gets the same fallback."""
        platform = {
            "imaging_plane_groups": [{"acquisition_framerate_Hz": 4.0}]
        }
        loaded = _direct(io.SCHEMA_MINIMAL, {}, platform)
        self.assertEqual(loaded.get_frame_rate(), 4.0)

    def test_cli_override_used_when_metadata_silent(self) -> None:
        """The CLI override fills in and is announced."""
        loaded = _direct(io.SCHEMA_V1, _v1_session())
        with self.assertLogs(core.logger, level="WARNING"):
            rate = loaded.get_frame_rate(cli_override=11.0)
        self.assertEqual(rate, 11.0)

    def test_cli_override_never_beats_metadata(self) -> None:
        """The override is a fallback, not an override of a real value."""
        loaded = _direct(io.SCHEMA_V1, _v1_session(30.0))
        with self.assertNoLogs(core.logger, level="WARNING"):
            self.assertEqual(loaded.get_frame_rate(cli_override=11.0), 30.0)

    def test_optional_miss_returns_none(self) -> None:
        """required=False yields None instead of raising."""
        loaded = _direct(io.SCHEMA_V1, _v1_session())
        self.assertIsNone(loaded.get_frame_rate(required=False))

    def test_required_miss_names_files_and_version(self) -> None:
        """The error names the core file, platform.json and the version."""
        loaded = _direct(io.SCHEMA_V2, _v2_acquisition())
        with self.assertRaises(ValueError) as ctx:
            loaded.get_frame_rate()
        message = str(ctx.exception)
        self.assertIn("acquisition.json", message)
        self.assertIn(io.PLATFORM_FILE, message)
        self.assertIn(io.SCHEMA_V2, message)
        self.assertIn("/data", message)

    def test_required_miss_without_an_input_dir_still_readable(self) -> None:
        """A directory-less object falls back to a generic label."""
        held = CoreMetadata(
            core_path=Path("session.json"),
            version=io.SCHEMA_V1,
            core_raw=_v1_session(),
        )
        with self.assertRaises(ValueError) as ctx:
            held.get_frame_rate()
        self.assertIn("the input directory", str(ctx.exception))


class TestIdentifiers(_CoreFileCase):
    """Instrument, subject, and dataset reads."""

    def test_instrument_v1(self) -> None:
        """v1 instrument id comes from rig_id."""
        loaded = _direct(io.SCHEMA_V1, {"rig_id": "MESO.1"})
        self.assertEqual(loaded.get_instrument_id(), "MESO.1")

    def test_instrument_v2(self) -> None:
        """v2 instrument id comes from instrument_id."""
        loaded = _direct(io.SCHEMA_V2, {"instrument_id": "MESO.2"})
        self.assertEqual(loaded.get_instrument_id(), "MESO.2")

    def test_instrument_minimal(self) -> None:
        """The minimal document spells it as v2 does."""
        loaded = self.load(io.MINIMAL_CORE_FILE, {"instrument_id": "BERG.1"})
        self.assertEqual(loaded.get_instrument_id(), "BERG.1")

    def test_instrument_missing(self) -> None:
        """Missing instrument id -> None."""
        self.assertIsNone(_direct(io.SCHEMA_V2, {}).get_instrument_id())

    def test_instrument_required_raises(self) -> None:
        """required=True raises ValueError naming the field and file."""
        loaded = _direct(io.SCHEMA_V2, {})
        with self.assertRaises(ValueError) as ctx:
            loaded.get_instrument_id(required=True)
        self.assertIn("instrument_id", str(ctx.exception))
        self.assertIn("acquisition.json", str(ctx.exception))

    def test_instrument_v1_required_error_names_rig_id(self) -> None:
        """The v1 error names the key v1 actually uses."""
        loaded = _direct(io.SCHEMA_V1, {}, name="session.json")
        with self.assertRaises(ValueError) as ctx:
            loaded.get_instrument_id(required=True)
        self.assertIn("rig_id", str(ctx.exception))

    def test_instrument_required_present(self) -> None:
        """required=True returns the value when present."""
        loaded = _direct(io.SCHEMA_V1, {"rig_id": "MESO.1"})
        self.assertEqual(loaded.get_instrument_id(required=True), "MESO.1")

    def test_subject_canonical(self) -> None:
        """subject_id is read from the core dict first."""
        self.assertEqual(core._subject_id({"subject_id": 12345}), "12345")

    def test_subject_fallback(self) -> None:
        """subject_id falls back to subject.json when core omits it."""
        self.assertEqual(core._subject_id({}, {"subject_id": "999"}), "999")

    def test_subject_none(self) -> None:
        """subject_id is None when no source provides it."""
        self.assertIsNone(core._subject_id({}))
        self.assertIsNone(core._subject_id({}, {}))

    def test_subject_method_prefers_the_core_document(self) -> None:
        """The method wires the core dict ahead of subject.json."""
        (self.root / io.V1_CORE_FILE).write_text(
            json.dumps({"subject_id": "canonical"})
        )
        (self.root / io.SUBJECT_FILE).write_text(
            json.dumps({"subject_id": "fallback"})
        )
        self.assertEqual(
            CoreMetadata.load(self.root).get_subject_id(), "canonical"
        )

    def test_subject_method_falls_back_to_the_sibling(self) -> None:
        """subject.json covers a core document that omits the id."""
        (self.root / io.V1_CORE_FILE).write_text(json.dumps({}))
        (self.root / io.SUBJECT_FILE).write_text(
            json.dumps({"subject_id": "999"})
        )
        self.assertEqual(CoreMetadata.load(self.root).get_subject_id(), "999")

    def test_dataset_name(self) -> None:
        """dataset name comes from data_description name."""
        self.assertEqual(
            core._dataset_name({"name": "ecephys_1"}), "ecephys_1"
        )
        self.assertIsNone(core._dataset_name(None))
        self.assertIsNone(core._dataset_name({}))

    def test_dataset_name_falls_back_to_the_core_dict(self) -> None:
        """A minimal document with no data_description supplies it itself."""
        self.assertEqual(
            core._dataset_name(None, {"dataset_name": "meso_1"}),
            "meso_1",
        )
        self.assertEqual(
            core._dataset_name({}, {"dataset_name": 772414}), "772414"
        )
        self.assertIsNone(core._dataset_name(None, {}))

    def test_data_description_wins_over_the_core_dict(self) -> None:
        """data_description.json is the authority on the asset name."""
        self.assertEqual(
            core._dataset_name(
                {"name": "canonical"}, {"dataset_name": "fallback"}
            ),
            "canonical",
        )

    def test_dataset_name_method_reads_the_sibling(self) -> None:
        """The method wires data_description.json ahead of the core dict."""
        (self.root / io.MINIMAL_CORE_FILE).write_text(
            json.dumps({"dataset_name": "fallback"})
        )
        (self.root / io.DATA_DESCRIPTION_FILE).write_text(
            json.dumps({"name": "canonical"})
        )
        self.assertEqual(
            CoreMetadata.load(self.root).get_dataset_name(), "canonical"
        )

    def test_dataset_name_method_falls_back_to_the_core_dict(self) -> None:
        """A minimal document with no sibling still names itself."""
        loaded = self.load(io.MINIMAL_CORE_FILE, {"dataset_name": "meso_1"})
        self.assertEqual(loaded.get_dataset_name(), "meso_1")


class TestFovPairs(unittest.TestCase):
    """Targeted-structure parsing and per-version pair reduction."""

    def test_acronym_shapes(self) -> None:
        """acronym parsing tolerates str, dict, None, and other."""
        self.assertIsNone(core._acronym_from_targeted_structure(None))
        self.assertEqual(core._acronym_from_targeted_structure("DLS"), "DLS")
        self.assertEqual(
            core._acronym_from_targeted_structure({"acronym": "VISp"}),
            "VISp",
        )
        self.assertIsNone(core._acronym_from_targeted_structure({"other": 1}))
        self.assertIsNone(core._acronym_from_targeted_structure(42))

    def test_pairs_from_records_drops_everything_else(self) -> None:
        """Only the index and the structure survive the reduction."""
        records = core._plane_records_v1(
            _v1_session(fovs=[{"index": 3, "imaging_depth": 100}])
        )
        self.assertEqual(core._pairs_from_records(records), [(3, None)])


class TestPlaneRecordDeduplication(unittest.TestCase):
    """Repeated epoch descriptions resolve to physical planes."""

    def test_v1_repeated_epoch_fovs_collapse(self) -> None:
        """Identical v1 FOVs on separate streams produce one plane."""
        fov = {
            "index": 0,
            "targeted_structure": "Primary Motor Cortex",
            "imaging_depth": 110,
        }
        session = _v1_session(fovs=[fov, dict(fov), dict(fov)])
        metadata = _direct(io.SCHEMA_V1, session)
        self.assertEqual(len(metadata.get_plane_records()), 1)
        self.assertEqual(metadata.get_fov_ids(), ("plane_0",))

    def test_distinct_plane_indices_remain_distinct(self) -> None:
        """Deduplication does not collapse true multiplane records."""
        session = _v1_session(
            fovs=[
                {"index": 0, "targeted_structure": "VISp"},
                {"index": 1, "targeted_structure": "VISp"},
            ]
        )
        metadata = _direct(io.SCHEMA_V1, session)
        self.assertEqual(
            [r["plane_index"] for r in metadata.get_plane_records()], [0, 1]
        )

    def test_minimal_repeated_planes_collapse(self) -> None:
        """Repeated minimal plane descriptions also produce one plane."""
        plane = {"plane_index": 0, "structure": "VISp", "depth": 150}
        metadata = _direct(
            io.SCHEMA_MINIMAL,
            {"planes": [plane, dict(plane)]},
        )
        self.assertEqual(len(metadata.get_plane_records()), 1)
        self.assertEqual(metadata.get_fov_ids(), ("plane_0",))

    def test_conflicting_records_raise(self) -> None:
        """A repeated index with different metadata fails loudly."""
        session = _v1_session(
            fovs=[
                {"index": 0, "imaging_depth": 100},
                {"index": 0, "imaging_depth": 110},
            ]
        )
        with self.assertRaisesRegex(ValueError, "plane index 0"):
            _direct(io.SCHEMA_V1, session).get_plane_records()

    def test_upgraded_v2_stack_and_epoch_images(self) -> None:
        """Upgraded Bergamo shape ignores stack channels and keeps epochs."""
        stack = _planar_image(
            [
                {
                    "plane_index": None,
                    "targeted_structure": {"acronym": "MO"},
                    "depth": 90,
                }
            ]
        )
        stack["object_type"] = _STACK
        epoch_plane = _planar_image(
            [
                {
                    "plane_index": None,
                    "targeted_structure": {"acronym": "MO"},
                    "depth": 110,
                }
            ]
        )
        acquisition = _v2_from_images(
            [stack, epoch_plane, dict(epoch_plane), dict(epoch_plane)]
        )
        acquisition["stimulus_epochs"] = [
            {
                "stimulus_name": "spontaneous activity",
                "output_parameters": {"tiff_stem": "spont"},
            },
            {
                "stimulus_name": "spontaneous activity",
                "output_parameters": {"tiff_stem": "spontpost"},
            },
            {
                "stimulus_name": "single neuron BCI conditioning",
                "output_parameters": {
                    "tiff_stem": "neuron8_to_17_again_again"
                },
            },
        ]
        metadata = _direct(io.SCHEMA_V2, acquisition)
        records = metadata.get_plane_records()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["depth"], 110.0)
        self.assertEqual(metadata.get_fov_ids(), ("plane_0",))
        self.assertEqual(
            [e["tiff_stem"] for e in metadata.get_epoch_records()],
            ["spont", "spontpost", "neuron8_to_17_again_again"],
        )


class TestGetFovIds(_CoreFileCase):
    """Canonical plane ids from every document shape."""

    def test_v1(self) -> None:
        """A single v1 plane is named for the single-plane scheme."""
        session = _v1_session(
            fovs=[{"index": 0, "targeted_structure": "VISp"}]
        )
        self.assertEqual(
            _direct(io.SCHEMA_V1, session).get_fov_ids(), ("plane_0",)
        )

    def test_v2(self) -> None:
        """The v2 layout yields the same id for the same acquisition."""
        acq = _v2_acquisition(
            planes=[{"plane_index": 0, "targeted_structure": "VISp"}]
        )
        self.assertEqual(
            _direct(io.SCHEMA_V2, acq).get_fov_ids(), ("plane_0",)
        )

    def test_minimal_through_load(self) -> None:
        """A minimal document on disk yields canonical multi-plane ids."""
        loaded = self.load(
            io.MINIMAL_CORE_FILE,
            {"planes": [{"structure": "VISl"}, {"structure": "VISp"}]},
        )
        self.assertEqual(loaded.get_fov_ids(), ("VISl_0", "VISp_1"))

    def test_no_planes_yields_no_ids(self) -> None:
        """A document listing no planes has no ids to build."""
        self.assertEqual(_direct(io.SCHEMA_V1, {}).get_fov_ids(), ())


class TestPlaneRecordsV2Filtering(unittest.TestCase):
    """Only planar images contribute planes."""

    PLANES = [{"plane_index": 0, "targeted_structure": "VISp"}]

    def test_a_non_planar_image_is_skipped(self) -> None:
        """An image of another object_type yields no planes."""
        acq = _v2_acquisition(30.0, planes=self.PLANES)
        images = acq["data_streams"][0]["configurations"][0]["images"]
        images[0] = dict(images[0], object_type="Some other image")
        self.assertEqual(core._plane_records_v2(acq), [])

    def test_the_same_image_as_planar_does_contribute(self) -> None:
        """The control: only object_type differs between the two cases."""
        acq = _v2_acquisition(30.0, planes=self.PLANES)
        self.assertEqual(len(core._plane_records_v2(acq)), 1)


class TestNullPlaneIndices(unittest.TestCase):
    """An explicit null index must not crash plane reading."""

    def test_v1_null_index_defaults_to_zero(self) -> None:
        """A v1 FOV with index: null is treated as plane 0."""
        session = _v1_session(
            fovs=[{"index": None, "targeted_structure": "VISp"}]
        )
        records = core._plane_records_v1(session)
        self.assertEqual([r["plane_index"] for r in records], [0])

    def test_v2_null_plane_index_defaults_to_zero(self) -> None:
        """A v2 plane with plane_index: null is treated as plane 0."""
        acq = _v2_acquisition(
            30.0, planes=[{"plane_index": None, "targeted_structure": "VISp"}]
        )
        records = core._plane_records_v2(acq)
        self.assertEqual([r["plane_index"] for r in records], [0])


class TestUnknownVersionRefusedAtConstruction(unittest.TestCase):
    """An unrecognised version cannot reach a read at all.

    Holding the version as a :class:`SchemaVersion` is what lets every method
    dispatch exhaustively. There used to be seven defensive branches, each an
    opportunity to write ``else`` and have it silently mean v2; the check is
    now one coercion, before any read happens.
    """

    def test_an_unknown_token_is_rejected(self) -> None:
        """Construction raises, naming the offending value."""
        with self.assertRaises(ValueError) as ctx:
            _direct(UNKNOWN_VERSION, {})
        self.assertIn(UNKNOWN_VERSION, str(ctx.exception))

    def test_a_v2_shaped_document_does_not_excuse_it(self) -> None:
        """A readable document is still refused under a bad version."""
        with self.assertRaises(ValueError):
            _direct(UNKNOWN_VERSION, _v2_acquisition(30.0))

    def test_a_plain_string_is_coerced(self) -> None:
        """A caller may pass the string it already has."""
        built = _direct("v1", {"rig_id": "MESO.1"})
        self.assertIs(built.version, io.SchemaVersion.V1)
        self.assertEqual(built.get_instrument_id(), "MESO.1")

    def test_a_member_is_accepted_unchanged(self) -> None:
        """Passing the member itself is the canonical form."""
        built = _direct(io.SchemaVersion.MINIMAL, {})
        self.assertIs(built.version, io.SchemaVersion.MINIMAL)

    def test_the_member_set_is_exactly_three(self) -> None:
        """Canary: adding a version means revisiting every dispatch.

        The methods dispatch exhaustively over these three, with the last
        branch handling MINIMAL rather than raising. A fourth member would
        silently take that branch, so this test fails the moment one is added.
        """
        self.assertEqual(
            set(io.SchemaVersion),
            {
                io.SchemaVersion.V1,
                io.SchemaVersion.V2,
                io.SchemaVersion.MINIMAL,
            },
        )


class TestVersionIndependentReads(unittest.TestCase):
    """The three reads that need no version branch."""

    def test_they_work_for_every_version(self) -> None:
        """subject id, dataset name and epochs read alike from all three."""
        raw = {
            "subject_id": "1",
            "dataset_name": "ds",
            "stimulus_epochs": [{"stimulus_name": "spont"}],
        }
        for version in io.SchemaVersion:
            with self.subTest(version=str(version)):
                built = _direct(version, raw)
                self.assertEqual(built.get_subject_id(), "1")
                self.assertEqual(built.get_dataset_name(), "ds")
                self.assertEqual(len(built.get_epoch_records()), 1)


class TestAsInt(unittest.TestCase):
    """Safe int coercion over raw metadata values."""

    def test_coerces_int_float_and_string(self) -> None:
        """Numeric shapes produced by both v1 and v2 are accepted."""
        self.assertEqual(core._as_int(3), 3)
        self.assertEqual(core._as_int(3.7), 3)
        self.assertEqual(core._as_int("4"), 4)

    def test_none_is_not_an_error(self) -> None:
        """An explicit JSON null yields None rather than TypeError."""
        self.assertIsNone(core._as_int(None))

    def test_uncoercible_warns_and_returns_none(self) -> None:
        """A non-numeric value is reported and dropped."""
        with self.assertLogs(core.logger, level="WARNING"):
            self.assertIsNone(core._as_int("abc"))


class TestAsFloat(unittest.TestCase):
    """Safe float coercion over raw metadata values."""

    def test_coerces_numeric_strings(self) -> None:
        """v1 assets carry numbers as strings."""
        self.assertEqual(core._as_float("1.5"), 1.5)
        self.assertEqual(core._as_float(2), 2.0)

    def test_none_is_not_an_error(self) -> None:
        """An explicit JSON null yields None rather than TypeError."""
        self.assertIsNone(core._as_float(None))

    def test_uncoercible_warns_and_returns_none(self) -> None:
        """A non-numeric value is reported and dropped."""
        with self.assertLogs(core.logger, level="WARNING") as logs:
            self.assertIsNone(core._as_float("abc"))
        self.assertIn("abc", logs.output[0])


class TestToMicrometers(unittest.TestCase):
    """Length conversion, including the per-pixel spellings v1 carries."""

    def test_none_value(self) -> None:
        """No magnitude means no result, whatever the unit."""
        self.assertIsNone(core._to_micrometers(None, "mm"))

    def test_none_unit_is_micrometres(self) -> None:
        """An absent unit matches the schema default of micrometres."""
        self.assertEqual(core._to_micrometers(1.5, None), 1.5)

    def test_micrometre_aliases(self) -> None:
        """Every spelling the documents use resolves to a factor of one."""
        for unit in ("micrometer", "micrometre", "micron", "microns", "um"):
            with self.subTest(unit=unit):
                self.assertEqual(core._to_micrometers(2.0, unit), 2.0)

    def test_millimetre_conversion_changes_the_number(self) -> None:
        """A real conversion is applied, not assumed to be a no-op."""
        self.assertEqual(core._to_micrometers(0.5, "mm"), 500.0)

    def test_per_pixel_spellings(self) -> None:
        """'um/pixel' is what real v1 assets carry, so it must convert."""
        for unit in (
            "um/pixel",
            "um/px",
            "micron per pixel",
            "  UM/Pixel  ",
        ):
            with self.subTest(unit=unit):
                self.assertEqual(core._to_micrometers(0.8, unit), 0.8)

    def test_per_pixel_spelling_with_conversion(self) -> None:
        """The denominator is stripped before the factor is applied."""
        self.assertEqual(core._to_micrometers(0.001, "mm/pixel"), 1.0)

    def test_unrecognised_unit_warns_and_drops_the_value(self) -> None:
        """An unknown unit is never passed through as micrometres."""
        with self.assertLogs(core.logger, level="WARNING") as logs:
            self.assertIsNone(core._to_micrometers(3.0, "furlongs"))
        self.assertIn("furlongs", logs.output[0])


class TestPlaneRecordsV1(unittest.TestCase):
    """Rich per-plane records from a v1 session."""

    def test_full_fov(self) -> None:
        """Every v1 FOV field maps onto its record key."""
        session = _v1_session(
            fovs=[
                {
                    "index": 2,
                    "targeted_structure": {"acronym": "VISp"},
                    "imaging_depth": "150",
                    "imaging_depth_unit": "micrometer",
                    "coupled_fov_index": 3,
                    "fov_scale_factor": 0.78,
                    "fov_scale_factor_unit": "um/pixel",
                    "fov_width": 512,
                    "fov_height": 512,
                }
            ]
        )
        (record,) = core._plane_records_v1(session)
        self.assertEqual(
            record,
            {
                "plane_index": 2,
                "structure": "VISp",
                "depth": 150.0,
                "depth_unit": "micrometer",
                "coupled_plane_index": 3,
                "channel_name": None,
                "scale_factor": 0.78,
                "scale_factor_unit": "um/pixel",
                "um_per_pixel": 0.78,
                "width": 512,
                "height": 512,
            },
        )

    def test_bare_structure_string_and_missing_index(self) -> None:
        """An early-v1 acronym string and an index-less FOV both read."""
        session = _v1_session(fovs=[{"targeted_structure": "DLS"}])
        (record,) = core._plane_records_v1(session)
        self.assertEqual(record["plane_index"], 0)
        self.assertEqual(record["structure"], "DLS")

    def test_coordinate_unit_wins_over_scale_factor_unit(self) -> None:
        """fov_coordinate_unit is the richer of the two v1 spellings."""
        session = _v1_session(
            fovs=[
                {
                    "index": 0,
                    "fov_scale_factor": 0.5,
                    "fov_coordinate_unit": "mm",
                    "fov_scale_factor_unit": "um/pixel",
                }
            ]
        )
        (record,) = core._plane_records_v1(session)
        self.assertEqual(record["scale_factor_unit"], "mm")
        self.assertEqual(record["um_per_pixel"], 500.0)

    def test_missing_geometry_stays_none(self) -> None:
        """Absent depth and dimensions are None, never a guessed default."""
        session = _v1_session(fovs=[{"index": 0}])
        (record,) = core._plane_records_v1(session)
        for key in ("depth", "width", "height", "um_per_pixel"):
            with self.subTest(key=key):
                self.assertIsNone(record[key])
        self.assertEqual(record["depth_unit"], core.DEFAULT_LENGTH_UNIT)


class TestPlaneRecordsV2(unittest.TestCase):
    """Rich per-plane records from a v2 acquisition."""

    def test_width_and_height_come_from_dimensions_scale(self) -> None:
        """PlanarImage.dimensions supplies the pixel dimensions."""
        acq = _v2_from_images(
            [_planar_image([{"plane_index": 0}], dimensions=[512, 480])]
        )
        (record,) = core._plane_records_v2(acq)
        self.assertEqual((record["width"], record["height"]), (512, 480))

    def test_short_and_absent_dimensions_stay_none(self) -> None:
        """A one-entry or absent scale list does not index out of range."""
        acq = _v2_from_images(
            [
                _planar_image([{"plane_index": 0}], dimensions=[512]),
                _planar_image([{"plane_index": 1}]),
            ]
        )
        short, absent = core._plane_records_v2(acq)
        self.assertEqual(short["width"], 512)
        self.assertIsNone(short["height"])
        self.assertIsNone(absent["width"])
        self.assertIsNone(absent["height"])

    def test_axis_unit_wins_over_dimensions_unit(self) -> None:
        """The imaging config's coordinate system is the better source."""
        acq = _v2_from_images(
            [
                _planar_image(
                    [{"plane_index": 0}],
                    transform=[_scale_transform(0.002)],
                    dimensions_unit="meter",
                )
            ],
            coordinate_system={"axis_unit": "millimeter"},
        )
        (record,) = core._plane_records_v2(acq)
        self.assertEqual(record["scale_factor_unit"], "millimeter")
        self.assertEqual(record["um_per_pixel"], 2.0)

    def test_acquisition_coordinate_system_supplies_the_unit(self) -> None:
        """A scale in the acquisition's millimetre system is not pixels.

        Mesoscope acquisitions declare no coordinate system on the imaging
        config, so the acquisition's applies; ``dimensions_unit`` is the unit
        of the pixel dimensions and must not be read as the scale's unit.
        """
        for key in ("global_coordinate_system", "coordinate_system"):
            with self.subTest(key=key):
                acq = _v2_from_images(
                    [
                        _planar_image(
                            [{"plane_index": 0}],
                            dimensions=[512, 512],
                            transform=[_scale_transform(0.00078, 0.00078)],
                            dimensions_unit="pixel",
                        )
                    ]
                )
                acq[key] = {"axis_unit": "millimeter"}
                (record,) = core._plane_records_v2(acq)
                self.assertEqual(record["scale_factor_unit"], "millimeter")
                self.assertAlmostEqual(record["um_per_pixel"], 0.78)

    def test_imaging_config_system_wins_over_acquisition(self) -> None:
        """The config's local coordinate system overrides the global one."""
        acq = _v2_from_images(
            [
                _planar_image(
                    [{"plane_index": 0}], transform=[_scale_transform(0.5)]
                )
            ]
        )
        acq["data_streams"][0]["configurations"][0][
            "local_coordinate_system"
        ] = {"axis_unit": "micrometer"}
        acq["global_coordinate_system"] = {"axis_unit": "millimeter"}
        (record,) = core._plane_records_v2(acq)
        self.assertEqual(record["scale_factor_unit"], "micrometer")
        self.assertEqual(record["um_per_pixel"], 0.5)

    def test_dimensions_unit_used_when_no_coordinate_system(self) -> None:
        """The image's own unit is the fallback, then micrometres."""
        acq = _v2_from_images(
            [
                _planar_image(
                    [{"plane_index": 0}],
                    transform=[_scale_transform(0.5)],
                    dimensions_unit="um/pixel",
                ),
            ]
        )
        (record,) = core._plane_records_v2(acq)
        self.assertEqual(record["scale_factor_unit"], "um/pixel")
        self.assertEqual(record["um_per_pixel"], 0.5)

    def test_default_unit_when_the_document_names_none(self) -> None:
        """Neither spelling present means micrometres, per the schema."""
        acq = _v2_from_images(
            [
                _planar_image(
                    [{"plane_index": 0}], transform=[_scale_transform(0.7)]
                )
            ]
        )
        (record,) = core._plane_records_v2(acq)
        self.assertEqual(record["scale_factor_unit"], core.DEFAULT_LENGTH_UNIT)
        self.assertEqual(record["um_per_pixel"], 0.7)

    def test_plane_fields(self) -> None:
        """Depth and coupling read from the plane, not the image."""
        acq = _v2_from_images(
            [
                _planar_image(
                    [
                        {
                            "plane_index": 1,
                            "targeted_structure": {"acronym": "VISl"},
                            "depth": 200,
                            "depth_unit": "micrometer",
                            "coupled_plane_index": 0,
                        }
                    ]
                )
            ]
        )
        (record,) = core._plane_records_v2(acq)
        self.assertEqual(record["structure"], "VISl")
        self.assertEqual(record["depth"], 200.0)
        self.assertEqual(record["coupled_plane_index"], 0)
        self.assertEqual(record["depth_unit"], "micrometer")

    def test_plane_without_a_depth_unit_gets_the_default(self) -> None:
        """A plane that omits the unit is read as micrometres."""
        acq = _v2_from_images([_planar_image([{"plane_index": 0}])])
        (record,) = core._plane_records_v2(acq)
        self.assertEqual(record["depth_unit"], core.DEFAULT_LENGTH_UNIT)

    def test_channel_name_comes_from_the_image(self) -> None:
        """Each plane carries its image's channel, or None without one."""
        named = _planar_image([{"plane_index": 0}])
        named["channel_name"] = "Channel2"
        acq = _v2_from_images([named, _planar_image([{"plane_index": 1}])])
        records = core._plane_records_v2(acq)
        self.assertEqual(
            [r["channel_name"] for r in records], ["Channel2", None]
        )


class TestPlaneRecordsMinimal(_CoreFileCase):
    """Rich per-plane records from a minimal document."""

    def test_plane_index_defaults_to_document_position(self) -> None:
        """A minimal plane without an index is identified by position."""
        loaded = self.load(
            io.MINIMAL_CORE_FILE,
            {"planes": [{"structure": "VISp"}, {"structure": "VISl"}]},
        )
        records = core._plane_records_minimal(loaded.core_raw)
        self.assertEqual([r["plane_index"] for r in records], [0, 1])

    def test_explicit_index_wins_over_position(self) -> None:
        """A stated plane_index is preserved, including zero."""
        records = core._plane_records_minimal(
            {"planes": [{"plane_index": 4}, {"plane_index": 0}]}
        )
        self.assertEqual([r["plane_index"] for r in records], [4, 0])

    def test_um_per_pixel_is_already_micrometres(self) -> None:
        """The minimal document states the scale in micrometres by name."""
        (record,) = core._plane_records_minimal(
            {
                "planes": [
                    {
                        "plane_index": 0,
                        "structure": "VISp",
                        "depth": "100",
                        "coupled_plane_index": 1,
                        "um_per_pixel": "0.9",
                        "width": 512,
                        "height": 512,
                    }
                ]
            }
        )
        self.assertEqual(record["um_per_pixel"], 0.9)
        self.assertEqual(record["scale_factor"], 0.9)
        self.assertEqual(record["scale_factor_unit"], core.DEFAULT_LENGTH_UNIT)
        self.assertEqual(record["depth"], 100.0)
        self.assertEqual(record["depth_unit"], core.DEFAULT_LENGTH_UNIT)
        self.assertEqual((record["width"], record["height"]), (512, 512))

    def test_explicit_depth_unit_is_kept(self) -> None:
        """A minimal plane may name its own depth unit."""
        (record,) = core._plane_records_minimal(
            {"planes": [{"depth": 1, "depth_unit": "mm"}]}
        )
        self.assertEqual(record["depth_unit"], "mm")

    def test_channel_name_is_copied(self) -> None:
        """A minimal plane may name its imaging channel."""
        (record,) = core._plane_records_minimal(
            {"planes": [{"channel_name": "Channel1"}]}
        )
        self.assertEqual(record["channel_name"], "Channel1")


class TestGetPlaneRecords(_CoreFileCase):
    """The plane-records method over all three document shapes."""

    def test_v1(self) -> None:
        """A v1 session's FOV becomes a record."""
        loaded = self.load(io.V1_CORE_FILE, _v1_session(fovs=[{"index": 7}]))
        self.assertEqual(loaded.get_plane_records()[0]["plane_index"], 7)

    def test_v2(self) -> None:
        """A v2 acquisition's plane becomes the same shape of record."""
        loaded = self.load(
            io.V2_CORE_FILE, _v2_acquisition(planes=[{"plane_index": 8}])
        )
        self.assertEqual(loaded.get_plane_records()[0]["plane_index"], 8)

    def test_minimal(self) -> None:
        """A minimal document's plane becomes the same shape of record."""
        loaded = self.load(
            io.MINIMAL_CORE_FILE, {"planes": [{"plane_index": 9}]}
        )
        self.assertEqual(loaded.get_plane_records()[0]["plane_index"], 9)

    def test_the_same_logical_plane_reads_alike_from_all_three(self) -> None:
        """One plane, three document shapes, one record."""
        expected = {
            "plane_index": 0,
            "structure": "VISp",
            "depth": 150.0,
            "depth_unit": "micrometer",
            "coupled_plane_index": 1,
            "channel_name": None,
            "scale_factor": 0.8,
            "scale_factor_unit": "micrometer",
            "um_per_pixel": 0.8,
            "width": 512,
            "height": 480,
        }
        documents = {
            io.SCHEMA_V1: _v1_session(
                fovs=[
                    {
                        "index": 0,
                        "targeted_structure": "VISp",
                        "imaging_depth": 150,
                        "coupled_fov_index": 1,
                        "fov_scale_factor": 0.8,
                        "fov_width": 512,
                        "fov_height": 480,
                    }
                ]
            ),
            io.SCHEMA_V2: _v2_from_images(
                [
                    _planar_image(
                        [
                            {
                                "plane_index": 0,
                                "targeted_structure": {"acronym": "VISp"},
                                "depth": 150,
                                "coupled_plane_index": 1,
                            }
                        ],
                        dimensions=[512, 480],
                        transform=[_scale_transform(0.8)],
                    )
                ]
            ),
            io.SCHEMA_MINIMAL: {
                "planes": [
                    {
                        "plane_index": 0,
                        "structure": "VISp",
                        "depth": 150,
                        "coupled_plane_index": 1,
                        "um_per_pixel": 0.8,
                        "width": 512,
                        "height": 480,
                    }
                ]
            },
        }
        for version, document in documents.items():
            with self.subTest(version=version):
                loaded = _direct(version, document)
                self.assertEqual(loaded.get_plane_records(), [expected])
                self.assertEqual(loaded.get_fov_ids(), ("plane_0",))
                self.assertEqual(loaded.get_um_per_pixel(), 0.8)


class TestFirstScaleV2(unittest.TestCase):
    """The v2 replacement for v1's scalar fov_scale_factor."""

    def test_first_component_wins(self) -> None:
        """Consumers need one isotropic number."""
        self.assertEqual(
            core._first_scale_v2([_scale_transform(0.78, 0.78)]), 0.78
        )

    def test_dimensions_are_never_read_as_a_scale(self) -> None:
        """A 512-pixel image with no transform yields None, not 512."""
        acq = _v2_from_images(
            [_planar_image([{"plane_index": 0}], dimensions=[512, 512])]
        )
        (record,) = core._plane_records_v2(acq)
        self.assertIsNone(record["scale_factor"])
        self.assertIsNone(record["um_per_pixel"])
        self.assertEqual(record["width"], 512)

    def test_no_transforms(self) -> None:
        """An absent or empty transform chain yields None."""
        self.assertIsNone(core._first_scale_v2(None))
        self.assertIsNone(core._first_scale_v2([]))

    def test_non_dict_entry_is_skipped(self) -> None:
        """A malformed entry does not stop the scan."""
        self.assertIsNone(core._first_scale_v2(["translation"]))
        self.assertEqual(
            core._first_scale_v2(["translation", _scale_transform(1.25)]),
            1.25,
        )

    def test_non_scale_transform_is_skipped(self) -> None:
        """Only the Scale entry of the chain carries the scale factor."""
        self.assertIsNone(
            core._first_scale_v2([{"object_type": "Translation"}])
        )

    def test_empty_scale_list_is_skipped(self) -> None:
        """A Scale with no components has nothing to return."""
        self.assertIsNone(core._first_scale_v2([_scale_transform()]))


class TestUmPerPixel(unittest.TestCase):
    """The acquisition-level micrometres-per-pixel read."""

    def test_v1_reads_the_lowest_plane_index_not_document_order(self) -> None:
        """Planes are listed out of order in real v1 assets."""
        session = _v1_session(
            fovs=[
                {"index": 2, "fov_scale_factor": 2.0},
                {"index": 0, "fov_scale_factor": 0.5},
                {"index": 1, "fov_scale_factor": 1.0},
            ]
        )
        self.assertEqual(
            _direct(io.SCHEMA_V1, session).get_um_per_pixel(), 0.5
        )

    def test_v2_reads_the_lowest_plane_index(self) -> None:
        """The same ordering rule holds for the v2 layout."""
        acq = _v2_from_images(
            [
                _planar_image(
                    [{"plane_index": 3}], transform=[_scale_transform(3.0)]
                ),
                _planar_image(
                    [{"plane_index": 1}], transform=[_scale_transform(1.0)]
                ),
            ]
        )
        self.assertEqual(_direct(io.SCHEMA_V2, acq).get_um_per_pixel(), 1.0)

    def test_minimal(self) -> None:
        """The minimal document's per-plane value is used directly."""
        blob = {
            "planes": [
                {"plane_index": 1, "um_per_pixel": 1.5},
                {"plane_index": 0, "um_per_pixel": 0.75},
            ]
        }
        self.assertEqual(
            _direct(io.SCHEMA_MINIMAL, blob).get_um_per_pixel(), 0.75
        )

    def test_a_plane_without_a_scale_is_skipped(self) -> None:
        """The lowest plane that declares one wins, not the lowest plane."""
        blob = {
            "planes": [
                {"plane_index": 0},
                {"plane_index": 1, "um_per_pixel": 1.25},
            ]
        }
        self.assertEqual(
            _direct(io.SCHEMA_MINIMAL, blob).get_um_per_pixel(), 1.25
        )

    def test_unconvertible_scale_yields_none(self) -> None:
        """A unit that cannot be converted is not defaulted to 1.0."""
        session = _v1_session(
            fovs=[
                {
                    "index": 0,
                    "fov_scale_factor": 0.8,
                    "fov_scale_factor_unit": "furlongs",
                }
            ]
        )
        with self.assertLogs(core.logger, level="WARNING"):
            self.assertIsNone(
                _direct(io.SCHEMA_V1, session).get_um_per_pixel()
            )

    def test_no_planes_yields_none(self) -> None:
        """A document listing no planes has no scale to report."""
        self.assertIsNone(_direct(io.SCHEMA_V1, {}).get_um_per_pixel())


class TestImagingConfigsV2(unittest.TestCase):
    """v2 configuration traversal."""

    def test_non_imaging_configurations_are_skipped(self) -> None:
        """A stream mixes imaging with other configuration types."""
        acq = {
            "data_streams": [
                {
                    "configurations": [
                        {"object_type": "Detector config"},
                        {"object_type": _IMAGING, "images": []},
                    ]
                }
            ]
        }
        configs = core._imaging_configs_v2(acq)
        self.assertEqual(len(configs), 1)
        self.assertEqual(configs[0]["object_type"], _IMAGING)

    def test_no_streams(self) -> None:
        """A document with no data streams has no imaging configs."""
        self.assertEqual(core._imaging_configs_v2({}), [])


class TestExcitationWavelength(_CoreFileCase):
    """Excitation wavelength across the three versions."""

    def test_v1_light_sources(self) -> None:
        """v1 reads the first data stream light source with a wavelength."""
        session = {
            "data_streams": [
                {"light_sources": [{}, {"wavelength": "920"}]},
            ]
        }
        self.assertEqual(core._excitation_wavelength_v1(session), 920.0)

    def test_v1_none(self) -> None:
        """No light source declaring a wavelength yields None."""
        self.assertIsNone(core._excitation_wavelength_v1({}))

    def test_v2_laser_config_under_a_channel(self) -> None:
        """v2 reads the channel's LaserConfig."""
        acq = _v2_from_images(
            [],
            channels=[
                {"light_sources": [{"object_type": _LASER, "wavelength": 910}]}
            ],
        )
        self.assertEqual(core._excitation_wavelength_v2(acq), 910.0)

    def test_v2_missing_object_type_is_treated_as_a_laser(self) -> None:
        """An untyped light source is read rather than skipped."""
        acq = _v2_from_images(
            [], channels=[{"light_sources": [{"wavelength": 940}]}]
        )
        self.assertEqual(core._excitation_wavelength_v2(acq), 940.0)

    def test_v2_other_config_type_is_skipped(self) -> None:
        """A non-laser light source is not read for excitation."""
        acq = _v2_from_images(
            [],
            channels=[
                {
                    "light_sources": [
                        {
                            "object_type": "Light emitting diode config",
                            "wavelength": 470,
                        },
                        {"object_type": _LASER, "wavelength": 920},
                    ]
                }
            ],
        )
        self.assertEqual(core._excitation_wavelength_v2(acq), 920.0)

    def test_v2_none(self) -> None:
        """A channel with no light sources yields None."""
        self.assertIsNone(core._excitation_wavelength_v2(_v2_from_images([])))

    def test_method_reads_all_three_versions(self) -> None:
        """Each version reads its own spelling through one method."""
        session = {"data_streams": [{"light_sources": [{"wavelength": 920}]}]}
        self.assertEqual(
            _direct(io.SCHEMA_V1, session).get_excitation_wavelength(), 920.0
        )
        acq = _v2_from_images(
            [],
            channels=[
                {"light_sources": [{"object_type": _LASER, "wavelength": 910}]}
            ],
        )
        self.assertEqual(
            _direct(io.SCHEMA_V2, acq).get_excitation_wavelength(), 910.0
        )
        loaded = self.load(io.MINIMAL_CORE_FILE, {"excitation_nm": "900"})
        self.assertEqual(loaded.get_excitation_wavelength(), 900.0)


class TestEmissionWavelength(_CoreFileCase):
    """Emission wavelength, which v1 simply does not record."""

    def test_v1_is_none_by_design(self) -> None:
        """v1 has no per-channel emission wavelength to read."""
        acq_shaped = _v2_from_images(
            [], channels=[{"emission_wavelength": 520}]
        )
        self.assertIsNone(
            _direct(io.SCHEMA_V1, acq_shaped).get_emission_wavelength()
        )

    def test_v2_reads_the_channel(self) -> None:
        """v2 reads channels[*].emission_wavelength."""
        acq = _v2_from_images(
            [], channels=[{}, {"emission_wavelength": "520"}]
        )
        self.assertEqual(
            _direct(io.SCHEMA_V2, acq).get_emission_wavelength(), 520.0
        )

    def test_v2_none(self) -> None:
        """No channel declaring one yields None."""
        self.assertIsNone(
            _direct(
                io.SCHEMA_V2, _v2_from_images([])
            ).get_emission_wavelength()
        )

    def test_minimal(self) -> None:
        """The minimal document spells it emission_nm."""
        loaded = self.load(io.MINIMAL_CORE_FILE, {"emission_nm": 515})
        self.assertEqual(loaded.get_emission_wavelength(), 515.0)


class TestTiffStemsByStartTime(unittest.TestCase):
    """The rig-side stream-notes index the epoch join uses."""

    def test_indexes_prefixed_notes_only(self) -> None:
        """A stream whose notes carry no stem is not indexed."""
        core_raw = {
            "data_streams": [
                {"stream_start_time": "T1", "notes": "tiff_stem:stem_a"},
                {"stream_start_time": "T2", "notes": "nothing to see"},
                {"stream_start_time": "T3"},
            ]
        }
        self.assertEqual(
            core._tiff_stems_by_start_time(core_raw), {"T1": "stem_a"}
        )

    def test_no_streams(self) -> None:
        """A document with no data streams yields an empty index."""
        self.assertEqual(core._tiff_stems_by_start_time({}), {})


class TestDisagreeingTiffStems(unittest.TestCase):
    """A document whose two stem routes disagree is reported, not trusted."""

    def test_disagreement_warns_and_prefers_the_stream_note(self) -> None:
        """The note wins, and the divergence reaches the log."""
        core_raw = {
            "data_streams": [
                {"stream_start_time": "T1", "notes": "tiff_stem:from_note"}
            ],
            "stimulus_epochs": [
                {
                    "stimulus_name": "spont",
                    "stimulus_start_time": "T1",
                    "output_parameters": {"tiff_stem": "from_epoch"},
                }
            ],
        }
        with self.assertLogs(core.logger, level="WARNING") as logged:
            records = core._epoch_records(core_raw)
        self.assertEqual(records[0]["tiff_stem"], "from_note")
        message = "".join(logged.output)
        self.assertIn("from_note", message)
        self.assertIn("from_epoch", message)

    def test_agreement_is_silent(self) -> None:
        """The audited case, where both routes carry the same stem."""
        core_raw = {
            "data_streams": [
                {"stream_start_time": "T1", "notes": "tiff_stem:spont"}
            ],
            "stimulus_epochs": [
                {
                    "stimulus_name": "spont",
                    "stimulus_start_time": "T1",
                    "output_parameters": {"tiff_stem": "spont"},
                }
            ],
        }
        with self.assertNoLogs(core.logger, level="WARNING"):
            records = core._epoch_records(core_raw)
        self.assertEqual(records[0]["tiff_stem"], "spont")


_BASE_EPOCH_KEYS = ("stimulus_name", "start_time", "tiff_stem", "modalities")


def _base(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Drop the annotations, leaving what :func:`core._epoch_records` reads.

    Parameters
    ----------
    records : list of dict
        Epoch records from :meth:`CoreMetadata.get_epoch_records`.

    Returns
    -------
    list of dict
        The records restricted to the four base keys.
    """
    return [{k: r[k] for k in _BASE_EPOCH_KEYS} for r in records]


class TestEpochRecords(_CoreFileCase):
    """Stimulus epochs read identically from every document shape."""

    EXPECTED = [
        {
            "stimulus_name": "spont",
            "start_time": "T1",
            "tiff_stem": "stem_a",
            "modalities": ("Visual",),
        }
    ]

    def test_v1_output_parameters_route(self) -> None:
        """v1 recorded the stem under stimulus_epochs output_parameters."""
        core_raw = {
            "stimulus_epochs": [
                {
                    "stimulus_name": "spont",
                    "stimulus_start_time": "T1",
                    "stimulus_modalities": ["Visual"],
                    "output_parameters": {"tiff_stem": "stem_a"},
                }
            ]
        }
        loaded = _direct(io.SCHEMA_V1, core_raw, name="session.json")
        self.assertEqual(_base(loaded.get_epoch_records()), self.EXPECTED)

    def test_v2_stream_notes_route(self) -> None:
        """v2 drops output_parameters, leaving the start-time join."""
        core_raw = {
            "data_streams": [
                {"stream_start_time": "T1", "notes": "tiff_stem:stem_a"}
            ],
            "stimulus_epochs": [
                {
                    "stimulus_name": "spont",
                    "stimulus_start_time": "T1",
                    "stimulus_modalities": ["Visual"],
                }
            ],
        }
        loaded = _direct(io.SCHEMA_V2, core_raw)
        self.assertEqual(_base(loaded.get_epoch_records()), self.EXPECTED)

    def test_both_routes_agree(self) -> None:
        """Real v1 assets carry both; the cross-check must not conflict."""
        core_raw = {
            "data_streams": [
                {"stream_start_time": "T1", "notes": "tiff_stem:stem_a"}
            ],
            "stimulus_epochs": [
                {
                    "stimulus_name": "spont",
                    "stimulus_start_time": "T1",
                    "stimulus_modalities": ["Visual"],
                    "output_parameters": {"tiff_stem": "stem_a"},
                }
            ],
        }
        self.assertEqual(core._epoch_records(core_raw), self.EXPECTED)

    def test_minimal_document(self) -> None:
        """The minimal document spells the same four fields itself."""
        loaded = self.load(
            io.MINIMAL_CORE_FILE,
            {
                "epochs": [
                    {
                        "stimulus_name": "spont",
                        "start_time": "T1",
                        "tiff_stem": "stem_a",
                        "modalities": ["Visual"],
                    }
                ]
            },
        )
        self.assertEqual(_base(loaded.get_epoch_records()), self.EXPECTED)

    def test_no_version_parameter(self) -> None:
        """One reader covers all versions, so no version is passed in."""
        self.assertEqual(
            core._epoch_records.__code__.co_varnames[:1], ("core_raw",)
        )

    def test_neither_route_yields_none_without_raising(self) -> None:
        """Requiring a stem is the call site's job, not the reader's."""
        core_raw = {"stimulus_epochs": [{"stimulus_name": "spont"}]}
        (record,) = core._epoch_records(core_raw)
        self.assertIsNone(record["tiff_stem"])
        self.assertIsNone(record["start_time"])
        self.assertEqual(record["modalities"], ())

    def test_document_order_is_preserved_exactly(self) -> None:
        """Reordering would change which frame range each epoch maps to."""
        core_raw = {
            "stimulus_epochs": [
                {
                    "stimulus_name": "third",
                    "stimulus_start_time": "T3",
                    "output_parameters": {"tiff_stem": "stem_c"},
                },
                {
                    "stimulus_name": "first",
                    "stimulus_start_time": "T1",
                    "output_parameters": {"tiff_stem": "stem_a"},
                },
                {
                    "stimulus_name": "second",
                    "stimulus_start_time": "T2",
                    "output_parameters": {"tiff_stem": "stem_b"},
                },
            ]
        }
        records = core._epoch_records(core_raw)
        self.assertEqual(
            [r["tiff_stem"] for r in records],
            ["stem_c", "stem_a", "stem_b"],
        )
        self.assertEqual(
            [r["start_time"] for r in records], ["T3", "T1", "T2"]
        )

    def test_modalities_are_coerced_to_a_tuple_of_strings(self) -> None:
        """An immutable field keeps a frozen consumer dataclass hashable."""
        core_raw = {
            "stimulus_epochs": [
                {"stimulus_modalities": ["Visual", "Auditory"]}
            ]
        }
        (record,) = core._epoch_records(core_raw)
        self.assertEqual(record["modalities"], ("Visual", "Auditory"))

    def test_module_logger_is_the_one_readers_warn_on(self) -> None:
        """The warnings the fleet greps for carry this module's name."""
        self.assertEqual(core.logger, logging.getLogger(core.__name__))


_FULL_MINIMAL = {
    "frame_rate": 30.0,
    "subject_id": "0322R",
    "dataset_name": "single-plane-ophys_0322R_2026-10-30_00-00-00",
    "session_start_time": "2026-10-30T09:00:00+00:00",
    "institution": "Kempner Institute",
    "subject": {
        "sex": "Male",
        "species": "Mus musculus",
        "date_of_birth": "2026-01-01",
        "genotype": "wt/wt",
    },
    "planes": [{"plane_index": 0, "um_per_pixel": 2.0}],
    "epochs": [{"start_time": "2026-10-30T09:05:00+00:00"}],
}


class TestNameOf(unittest.TestCase):
    """Names read from bare strings or named dicts."""

    def test_shapes(self) -> None:
        """A string, a named dict and None are all accepted."""
        self.assertEqual(core._name_of("Mus musculus"), "Mus musculus")
        self.assertEqual(
            core._name_of({"name": "Mus musculus"}), "Mus musculus"
        )
        self.assertIsNone(core._name_of({}))
        self.assertIsNone(core._name_of(None))


class TestSessionStartTime(_CoreFileCase):
    """The session start time, per schema version."""

    def test_v1(self) -> None:
        """v1 records session_start_time."""
        loaded = self.load(io.V1_CORE_FILE, {"session_start_time": "t1"})
        self.assertEqual(loaded.get_session_start_time(), "t1")

    def test_v2(self) -> None:
        """v2 records acquisition_start_time."""
        loaded = self.load(io.V2_CORE_FILE, {"acquisition_start_time": "t2"})
        self.assertEqual(loaded.get_session_start_time(), "t2")

    def test_minimal_explicit_wins_over_epochs(self) -> None:
        """An explicit minimal session_start_time is used as given."""
        loaded = self.load(io.MINIMAL_CORE_FILE, _FULL_MINIMAL)
        self.assertEqual(
            loaded.get_session_start_time(), "2026-10-30T09:00:00+00:00"
        )

    def test_minimal_falls_back_to_first_epoch(self) -> None:
        """Without session_start_time, the first epoch's start is used."""
        loaded = self.load(
            io.MINIMAL_CORE_FILE,
            {"epochs": [{"start_time": "e1"}, {"start_time": "e2"}]},
        )
        self.assertEqual(loaded.get_session_start_time(), "e1")

    def test_minimal_absent(self) -> None:
        """No start time and no epochs gives None."""
        loaded = self.load(io.MINIMAL_CORE_FILE, {})
        self.assertIsNone(loaded.get_session_start_time())


class TestSubjectDetails(_CoreFileCase):
    """Subject details from subject.json or the minimal subject block."""

    def test_minimal(self) -> None:
        """The minimal document's subject block is read."""
        loaded = self.load(io.MINIMAL_CORE_FILE, _FULL_MINIMAL)
        self.assertEqual(
            loaded.get_subject_details(),
            {
                "sex": "Male",
                "species": "Mus musculus",
                "date_of_birth": "2026-01-01",
                "genotype": "wt/wt",
            },
        )

    def test_v2_reads_subject_details(self) -> None:
        """v2 nests the fields under subject_details; species is a dict."""
        (self.root / io.SUBJECT_FILE).write_text(
            json.dumps(
                {
                    "subject_details": {
                        "sex": "Female",
                        "species": {"name": "Mus musculus"},
                        "date_of_birth": "2026-02-02",
                        "genotype": "Cre/wt",
                    }
                }
            )
        )
        loaded = self.load(io.V2_CORE_FILE, {})
        self.assertEqual(
            loaded.get_subject_details(),
            {
                "sex": "Female",
                "species": "Mus musculus",
                "date_of_birth": "2026-02-02",
                "genotype": "Cre/wt",
            },
        )

    def test_v1_reads_subject_json_flat(self) -> None:
        """v1 subject.json carries the fields at the top level."""
        (self.root / io.SUBJECT_FILE).write_text(
            json.dumps({"sex": "Male", "species": {"name": "Mus musculus"}})
        )
        details = self.load(io.V1_CORE_FILE, {}).get_subject_details()
        self.assertEqual(details["sex"], "Male")
        self.assertEqual(details["species"], "Mus musculus")
        self.assertIsNone(details["genotype"])

    def test_absent_everywhere(self) -> None:
        """No subject information gives all-None values."""
        details = self.load(io.MINIMAL_CORE_FILE, {}).get_subject_details()
        self.assertEqual(set(details.values()), {None})


class TestInstitution(_CoreFileCase):
    """The institution name."""

    def test_data_description_wins(self) -> None:
        """data_description.json's institution is canonical."""
        (self.root / io.DATA_DESCRIPTION_FILE).write_text(
            json.dumps({"institution": {"name": "AIND", "abbreviation": "A"}})
        )
        loaded = self.load(io.MINIMAL_CORE_FILE, {"institution": "other"})
        self.assertEqual(loaded.get_institution(), "AIND")

    def test_minimal_fallback(self) -> None:
        """A minimal document supplies it itself."""
        loaded = self.load(io.MINIMAL_CORE_FILE, {"institution": "Kempner"})
        self.assertEqual(loaded.get_institution(), "Kempner")

    def test_absent(self) -> None:
        """No institution gives None."""
        loaded = self.load(io.MINIMAL_CORE_FILE, {})
        self.assertIsNone(loaded.get_institution())


class TestCheckNwbRequirements(_CoreFileCase):
    """The NWB field report."""

    def test_complete_minimal_document(self) -> None:
        """A complete minimal document misses nothing."""
        report = self.load(
            io.MINIMAL_CORE_FILE, _FULL_MINIMAL
        ).check_nwb_requirements()
        self.assertEqual(report.missing_required, ())
        self.assertEqual(report.missing_optional, ())

    def test_empty_minimal_document(self) -> None:
        """An empty document misses every field, in declaration order."""
        report = self.load(io.MINIMAL_CORE_FILE, {}).check_nwb_requirements()
        self.assertEqual(report.missing_required, core.NWB_REQUIRED_FIELDS)
        self.assertEqual(report.missing_optional, core.NWB_OPTIONAL_FIELDS)

    def test_only_optional_missing_is_ok(self) -> None:
        """Missing optional fields do not fail the check."""
        blob = {
            "frame_rate": 30.0,
            "planes": [{"plane_index": 0}],
            "epochs": [{"start_time": "t"}],
        }
        report = self.load(io.MINIMAL_CORE_FILE, blob).check_nwb_requirements()
        self.assertEqual(report.missing_required, ())
        self.assertIn("sex", report.missing_optional)
        self.assertIn("subject_id", report.missing_optional)


class TestCheckPipelineRequirements(_CoreFileCase):
    """The full-pipeline field report, for every input version."""

    def test_complete_minimal_document(self) -> None:
        """A complete minimal document misses nothing."""
        blob = {**_FULL_MINIMAL, "raw_format": core.RAW_FORMAT_TIFF_STACK}
        loaded = self.load(io.MINIMAL_CORE_FILE, blob)
        self.assertEqual(loaded.check_pipeline_requirements(), ())

    def test_empty_minimal_document(self) -> None:
        """An empty document misses every field, in declaration order."""
        loaded = self.load(io.MINIMAL_CORE_FILE, {})
        self.assertEqual(
            loaded.check_pipeline_requirements(),
            core.PIPELINE_REQUIRED_FIELDS,
        )

    def test_v2_without_frame_rate(self) -> None:
        """A v2 document is checked, not skipped."""
        raw = {
            **_v2_acquisition(planes=[{}]),
            "instrument_id": "MESO.2",
            "acquisition_start_time": "2026-10-30T09:00:00+00:00",
        }
        self.assertEqual(
            _direct(io.SCHEMA_V2, raw).check_pipeline_requirements(),
            ("frame_rate",),
        )


def _aind_epoch(name: str, stem: Optional[str]) -> dict:
    """Build a v1/v2 stimulus epoch carrying an optional TIFF stem.

    Parameters
    ----------
    name : str
        Stimulus name.
    stem : str or None
        TIFF stem under ``output_parameters``.

    Returns
    -------
    dict
        A raw stimulus epoch dict.
    """
    epoch: Dict[str, Any] = {"stimulus_name": name}
    if stem is not None:
        epoch["output_parameters"] = {"tiff_stem": stem}
    return epoch


def _epoch_annotations(records: List[Dict[str, Any]]) -> List[tuple]:
    """Return each record's ``(photostim, reference, label)``.

    Parameters
    ----------
    records : list of dict
        Epoch records.

    Returns
    -------
    list of tuple
        One annotation triple per record.
    """
    return [(r["photostim"], r["reference"], r["label"]) for r in records]


class TestAindEpochAnnotations(unittest.TestCase):
    """v1 and v2 annotations reproduce the names the pipeline keyed on."""

    BERGAMO_EPOCHS = [
        _aind_epoch("spontaneous activity", "spont"),
        _aind_epoch("single neuron BCI conditioning", "neuron8"),
        _aind_epoch("2p photostimulation", "slm"),
        _aind_epoch("single neuron BCI conditioning", "neuron8_again"),
        _aind_epoch("2p photostimulation", "slmpost"),
    ]

    def test_bergamo_annotations_match_the_name_conventions(self) -> None:
        """Photostim by name, first BCI epoch as reference, stem labels."""
        for version in (io.SCHEMA_V1, io.SCHEMA_V2):
            with self.subTest(version=version):
                built = _direct(
                    version, {"stimulus_epochs": self.BERGAMO_EPOCHS}
                )
                self.assertEqual(
                    _epoch_annotations(built.get_epoch_records()),
                    [
                        (False, False, "spont"),
                        (False, True, "BCI"),
                        (True, False, "photostim"),
                        (False, False, "BCI"),
                        (True, False, "photostim_post"),
                    ],
                )

    def test_reference_skips_a_conditioning_epoch_without_a_stem(
        self,
    ) -> None:
        """A stemless epoch has no frames, so the next one is the reference."""
        built = _direct(
            io.SCHEMA_V2,
            {
                "stimulus_epochs": [
                    _aind_epoch("single neuron BCI conditioning", None),
                    _aind_epoch("single neuron BCI conditioning", "n2"),
                ]
            },
        )
        self.assertEqual(
            [r["reference"] for r in built.get_epoch_records()],
            [False, True],
        )

    def test_stemless_epoch_label_is_its_stimulus_name(self) -> None:
        """Without a stem the stimulus name is the only label available."""
        built = _direct(
            io.SCHEMA_V2, {"stimulus_epochs": [_aind_epoch("spont", None)]}
        )
        self.assertEqual(built.get_epoch_records()[0]["label"], "spont")


class TestMinimalEpochAnnotations(_CoreFileCase):
    """A minimal document states its annotations; defaults fill the rest."""

    def _records(self, epochs: List[dict]) -> List[Dict[str, Any]]:
        """Load a minimal document holding ``epochs``.

        Parameters
        ----------
        epochs : list of dict
            Raw minimal epochs.

        Returns
        -------
        list of dict
            The epoch records.
        """
        return self.load(
            io.MINIMAL_CORE_FILE, {"epochs": epochs}
        ).get_epoch_records()

    def test_defaults(self) -> None:
        """No photostim, every epoch a reference, labelled by name."""
        records = self._records(
            [
                {"stimulus_name": "recording", "tiff_stem": "file"},
                {"stimulus_name": "second", "tiff_stem": "b"},
            ]
        )
        self.assertEqual(
            _epoch_annotations(records),
            [(False, True, "recording"), (False, True, "second")],
        )

    def test_photostim_epochs_are_not_default_references(self) -> None:
        """A photostim epoch is left out of the default reference set."""
        records = self._records(
            [
                {"stimulus_name": "a", "tiff_stem": "a"},
                {"stimulus_name": "b", "tiff_stem": "b", "photostim": True},
            ]
        )
        self.assertEqual(
            _epoch_annotations(records),
            [(False, True, "a"), (True, False, "b")],
        )

    def test_stated_reference_turns_off_the_default(self) -> None:
        """Once any epoch states reference, unstated epochs are not."""
        records = self._records(
            [
                {"stimulus_name": "a", "tiff_stem": "a"},
                {"stimulus_name": "b", "tiff_stem": "b", "reference": True},
            ]
        )
        self.assertEqual([r["reference"] for r in records], [False, True])

    def test_stated_label(self) -> None:
        """A stated label is the NWB epoch name."""
        records = self._records(
            [{"stimulus_name": "a", "tiff_stem": "a", "label": "BCI"}]
        )
        self.assertEqual(records[0]["label"], "BCI")

    def test_non_boolean_flag_raises(self) -> None:
        """The string "false" would otherwise read as true."""
        for key in ("photostim", "reference"):
            with self.subTest(key=key):
                with self.assertRaises(ValueError) as ctx:
                    self._records(
                        [{"stimulus_name": "a", "tiff_stem": "a", key: "no"}]
                    )
                self.assertIn(key, str(ctx.exception))
                self.assertIn(io.MINIMAL_CORE_FILE, str(ctx.exception))

    def test_epochs_without_a_stem_are_not_default_references(self) -> None:
        """Only epochs with frames join the default reference set."""
        records = self._records(
            [{"stimulus_name": "a"}, {"stimulus_name": "b", "tiff_stem": "b"}]
        )
        self.assertEqual([r["reference"] for r in records], [False, True])

    def test_invalid_epochs_raise(self) -> None:
        """Each contradiction or typo fails with a message naming it."""
        cases = {
            "photo_stim": [{"stimulus_name": "a", "photo_stim": True}],
            "label must be": [{"stimulus_name": "a", "label": 5}],
            "both photostim and reference": [
                {
                    "stimulus_name": "a",
                    "tiff_stem": "a",
                    "photostim": True,
                    "reference": True,
                }
            ],
            "no tiff_stem": [{"stimulus_name": "a", "reference": True}],
            "share tiff_stem": [
                {"stimulus_name": "a", "tiff_stem": "x"},
                {"stimulus_name": "b", "tiff_stem": "x"},
            ],
        }
        for expected, epochs in cases.items():
            with self.subTest(expected=expected):
                with self.assertRaises(ValueError) as ctx:
                    self._records(epochs)
                self.assertIn(expected, str(ctx.exception))

    def test_tiff_stack_without_a_reference_raises(self) -> None:
        """Motion correction would otherwise fail later with no reference."""
        loaded = self.load(
            io.MINIMAL_CORE_FILE,
            {
                "raw_format": "tiff_stack",
                "epochs": [
                    {"stimulus_name": "a", "tiff_stem": "a", "photostim": True}
                ],
            },
        )
        with self.assertRaises(ValueError) as ctx:
            loaded.get_epoch_records()
        self.assertIn("no reference epoch", str(ctx.exception))


class TestRawFormat(_CoreFileCase):
    """The raw format is stated by a minimal document, else derived."""

    def test_derived_from_aind_instrument_ids(self) -> None:
        """Bergamo is a TIFF stack and any MESO id a mesoscope."""
        cases = (
            (io.SCHEMA_V1, {"rig_id": "Bergamo 2P Photostim"}, "tiff_stack"),
            (io.SCHEMA_V2, {"instrument_id": "Bergamo_2P"}, "tiff_stack"),
            (io.SCHEMA_V1, {"rig_id": "MESO.1"}, "mesoscope_aind"),
            (io.SCHEMA_V2, {"instrument_id": "422_meso2_x"}, "mesoscope_aind"),
            (io.SCHEMA_V2, {"instrument_id": "2P_rig_3"}, None),
            (io.SCHEMA_V2, {}, None),
        )
        for version, raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(
                    _direct(version, raw).get_raw_format(), expected
                )

    def test_aind_documents_ignore_a_raw_format_key(self) -> None:
        """Only a minimal document states the format."""
        built = _direct(
            io.SCHEMA_V2, {"instrument_id": "MESO.1", "raw_format": "x"}
        )
        self.assertEqual(built.get_raw_format(), core.RAW_FORMAT_MESOSCOPE)

    def test_minimal_stated_wins_over_the_instrument_id(self) -> None:
        """A stated format routes, whatever the id says."""
        loaded = self.load(
            io.MINIMAL_CORE_FILE,
            {"instrument_id": "MESO.1", "raw_format": "tiff_stack"},
        )
        self.assertEqual(loaded.get_raw_format(), core.RAW_FORMAT_TIFF_STACK)

    def test_minimal_falls_back_to_the_instrument_id(self) -> None:
        """Existing minimal documents with an AIND id keep routing."""
        loaded = self.load(io.MINIMAL_CORE_FILE, {"instrument_id": "MESO.1"})
        self.assertEqual(loaded.get_raw_format(), core.RAW_FORMAT_MESOSCOPE)

    def test_unknown_stated_format_raises(self) -> None:
        """A typo fails loudly rather than routing to nothing."""
        loaded = self.load(io.MINIMAL_CORE_FILE, {"raw_format": "tiffs"})
        with self.assertRaises(ValueError) as ctx:
            loaded.get_raw_format()
        self.assertIn("tiffs", str(ctx.exception))

    def test_required_and_unknown_raises(self) -> None:
        """The error names the field a collaborator would add."""
        loaded = self.load(io.MINIMAL_CORE_FILE, {"instrument_id": "rig"})
        self.assertIsNone(loaded.get_raw_format())
        with self.assertRaises(ValueError) as ctx:
            loaded.get_raw_format(required=True)
        self.assertIn("raw_format", str(ctx.exception))


class TestInstrument(_CoreFileCase):
    """The microscope is stated by a minimal document, else derived."""

    def test_v1_v2_state_only_the_id(self) -> None:
        """v1 and v2 report the id, with no manufacturer or description."""
        for raw in ({"instrument_id": "MESO.2"}, {}):
            with self.subTest(raw=raw):
                self.assertEqual(
                    _direct(io.SCHEMA_V2, raw).get_instrument(),
                    {
                        "name": raw.get("instrument_id"),
                        "manufacturer": None,
                        "description": None,
                    },
                )

    def test_minimal_block(self) -> None:
        """Stated values are used as written."""
        loaded = self.load(
            io.MINIMAL_CORE_FILE,
            {
                "instrument_id": "rig-a",
                "instrument": {
                    "name": "Lab scope",
                    "manufacturer": "Bruker",
                    "description": "Resonant 2P",
                },
            },
        )
        self.assertEqual(
            loaded.get_instrument(),
            {
                "name": "Lab scope",
                "manufacturer": "Bruker",
                "description": "Resonant 2P",
            },
        )

    def test_minimal_defaults(self) -> None:
        """The name falls back to the id; nothing else is invented."""
        loaded = self.load(io.MINIMAL_CORE_FILE, {"instrument_id": "rig-a"})
        self.assertEqual(
            loaded.get_instrument(),
            {"name": "rig-a", "manufacturer": None, "description": None},
        )


#: Strip rows of a 4660-row frame holding three 1536-row planes.
_THREE_STRIPS = (
    {"row_start": 0, "row_stop": 1536},
    {"row_start": 1562, "row_stop": 3098},
    {"row_start": 3124, "row_stop": 4660},
)


def _layout_doc(**overrides: Any) -> Dict[str, Any]:
    """A minimal three-plane tiff_stack document with a frame layout.

    Parameters
    ----------
    **overrides : Any
        Top-level keys to replace.

    Returns
    -------
    dict
        The document.
    """
    blob: Dict[str, Any] = {
        "raw_format": "tiff_stack",
        "planes": [{"plane_index": i} for i in range(3)],
        "frame_layout": {
            "frame_height": 4660,
            "frame_width": 512,
            "strips": [dict(s) for s in _THREE_STRIPS],
        },
    }
    blob.update(overrides)
    return blob


class TestFrameLayout(_CoreFileCase):
    """A minimal document may place several planes in one raw frame."""

    def layout(self, blob: Dict[str, Any]) -> Optional[core.FrameLayout]:
        """Load ``blob`` as a minimal document and read its layout.

        Parameters
        ----------
        blob : dict
            Minimal document.

        Returns
        -------
        FrameLayout or None
            The layout read.
        """
        return self.load(io.MINIMAL_CORE_FILE, blob).get_frame_layout()

    def assert_rejected(self, blob: Dict[str, Any], fragment: str) -> None:
        """Assert reading the layout raises an error naming ``fragment``.

        Parameters
        ----------
        blob : dict
            Minimal document.
        fragment : str
            Text the error must contain.
        """
        with self.assertRaises(ValueError) as ctx:
            self.layout(blob)
        self.assertIn(fragment, str(ctx.exception))

    def test_aind_documents_state_no_layout(self) -> None:
        """v1 and v2 documents never carry a layout."""
        for version in (io.SCHEMA_V1, io.SCHEMA_V2):
            with self.subTest(version=version):
                built = _direct(version, {"frame_layout": {}})
                self.assertIsNone(built.get_frame_layout())

    def test_absent_layout_is_none(self) -> None:
        """A document without a layout keeps whole frames."""
        self.assertIsNone(self.layout({"raw_format": "tiff_stack"}))
        self.assertIsNone(self.layout(_layout_doc(frame_layout=None)))

    def test_strips_follow_plane_order(self) -> None:
        """Each plane takes the strip at its position by default."""
        layout = self.layout(_layout_doc())
        self.assertEqual(
            (layout.frame_height, layout.frame_width), (4660, 512)
        )
        self.assertEqual(
            [(s.fov_id, s.row_start, s.row_stop) for s in layout.strips],
            [
                ("plane_0", 0, 1536),
                ("plane_1", 1562, 3098),
                ("plane_2", 3124, 4660),
            ],
        )
        self.assertEqual({s.height for s in layout.strips}, {1536})

    def test_strips_pair_with_fov_ids(self) -> None:
        """Strips are ordered by plane index and named by the fov ids."""
        planes = [
            {"plane_index": 2, "structure": "VISl", "strip": 0},
            {"plane_index": 0, "structure": "VISp", "strip": 2},
            {"plane_index": 1, "structure": "VISp", "strip": 1},
        ]
        loaded = self.load(io.MINIMAL_CORE_FILE, _layout_doc(planes=planes))
        layout = loaded.get_frame_layout()
        self.assertEqual(
            tuple(s.fov_id for s in layout.strips), loaded.get_fov_ids()
        )
        self.assertEqual(
            [(s.fov_id, s.row_start) for s in layout.strips],
            [("VISp_0", 3124), ("VISp_1", 1562), ("VISl_2", 0)],
        )

    def test_single_plane_layout_crops(self) -> None:
        """One strip crops the frame for a single plane."""
        blob = _layout_doc(planes=[{"height": 1536, "width": 512}])
        blob["frame_layout"]["strips"] = [dict(_THREE_STRIPS[1])]
        (strip,) = self.layout(blob).strips
        self.assertEqual((strip.fov_id, strip.row_start), ("plane_0", 1562))

    def test_only_tiff_stack_documents_state_a_layout(self) -> None:
        """A layout the mesoscope route would ignore fails loudly."""
        self.assert_rejected(
            _layout_doc(raw_format="mesoscope_aind"), "frame_layout"
        )

    def test_layout_shape_is_checked(self) -> None:
        """The block and each strip carry exactly their keys."""
        missing_width = _layout_doc()
        del missing_width["frame_layout"]["frame_width"]
        typo = _layout_doc()
        typo["frame_layout"]["strips"][0]["row_end"] = 1
        cases = (
            (_layout_doc(frame_layout=[1]), "must be an object"),
            (missing_width, "frame_width"),
            (typo, "row_end"),
        )
        for blob, fragment in cases:
            with self.subTest(fragment=fragment):
                self.assert_rejected(blob, fragment)

    def test_dimensions_are_positive_integers(self) -> None:
        """Strings, booleans, fractions and zero are refused."""
        for value in ("4660", True, 4660.0, 0):
            blob = _layout_doc()
            blob["frame_layout"]["frame_height"] = value
            with self.subTest(value=value):
                self.assert_rejected(blob, "frame_height")

    def test_strips_must_be_a_non_empty_list(self) -> None:
        """A layout with no strips places no plane."""
        for strips in ([], {"row_start": 0}):
            blob = _layout_doc()
            blob["frame_layout"]["strips"] = strips
            with self.subTest(strips=strips):
                self.assert_rejected(blob, "non-empty list")

    def test_strips_lie_inside_the_frame(self) -> None:
        """A strip must be non-empty and end within the frame."""
        for rows in ((0, 4661), (100, 100), (-1, 10)):
            blob = _layout_doc()
            blob["frame_layout"]["strips"][0] = {
                "row_start": rows[0],
                "row_stop": rows[1],
            }
            with self.subTest(rows=rows):
                self.assert_rejected(blob, "strip 0")

    def test_strips_do_not_overlap(self) -> None:
        """Two planes cannot share rows."""
        blob = _layout_doc()
        blob["frame_layout"]["strips"][2] = {
            "row_start": 3000,
            "row_stop": 3200,
        }
        self.assert_rejected(blob, "overlap")

    def test_each_plane_takes_one_strip(self) -> None:
        """Plane and strip counts match, and no strip is used twice."""
        repeated = [{"plane_index": i, "strip": 0} for i in range(3)]
        cases = (
            (_layout_doc(planes=[{}, {}]), "2 planes"),
            (_layout_doc(planes=repeated), "exactly once"),
            (_layout_doc(planes=[{"strip": "1"}, {}, {}]), "plane 0 strip"),
        )
        for blob, fragment in cases:
            with self.subTest(fragment=fragment):
                self.assert_rejected(blob, fragment)

    def test_plane_indices_are_unique(self) -> None:
        """Two planes with one index cannot be told apart."""
        planes = [{"plane_index": 0}, {"plane_index": 0}, {"plane_index": 1}]
        self.assert_rejected(_layout_doc(planes=planes), "plane_index")

    def test_stated_plane_size_matches_its_strip(self) -> None:
        """A stated height or width that disagrees with the strip raises."""
        matching = [{"height": 1536, "width": 512} for _ in range(3)]
        self.assertIsNotNone(self.layout(_layout_doc(planes=matching)))
        for key, value in (("height", 512), ("width", 1536)):
            planes = [{}, {key: value}, {}]
            with self.subTest(key=key):
                self.assert_rejected(_layout_doc(planes=planes), key)


if __name__ == "__main__":
    unittest.main()
