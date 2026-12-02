from __future__ import annotations

import hashlib
import re
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

import fitz  # PyMuPDF
import pandas as pd
import streamlit as st
import os
import tempfile
import threading
from pathlib import Path

from exports.test_sheet_export import (
    create_excel_bytes,
    create_test_sheet_export_zip,
)

# =============================================================================
# CONFIGURATION
# =============================================================================

PROCEDURE_REFERENCE_DEFAULT = "C1252-TAC-0274"
PROCEDURE_TITLE_DEFAULT = "Trackside ATC Low-Speed Dynamic Test Procedure"

MAX_PDF_SIZE_MB = 100
MAX_EVIDENCE_LENGTH = 3000

# =============================================================================
# TEST DEFINITIONS
#
# These are generic procedure-level rules.
# No station-specific chainage, branch, section, location or variant is fixed.
# =============================================================================

TEST_RULES: Dict[str, Dict[str, Any]] = {
    "LS01": {
        "id": "ATC-TNC-TRA-LS01",
        "name": "MTIB Initialization Test",
        "short_name": "MTIB Initialization",
        "patterns": [
            r"\bMTIB\b",
            r"MOVING\s+TRAIN\s+INITIALISATION",
            r"MOVING\s+TRAIN\s+INITIALIZATION",
        ],
        "checks": [
            ("Selected Mode", "RM", "Y / N"),
            ("Localisation Status", "Out Loc", "Y / N"),
            ("Cross MTIB", "Localisation becomes Wait Loc", "Y / N"),
            ("Beacon Codes", "Record and compare with approved design", "Record"),
            ("Calibration", "Record A-car number and calibration", "mm"),
            ("Localisation Status", "Total Loc", "Y / N"),
        ],
    },
    "LS02": {
        "id": "ATC-TNC-TRA-LS02",
        "name": "STIB Initialization Test",
        "short_name": "STIB Initialization",
        "patterns": [
            r"\bSTIB\b",
            r"STATIONARY\s+TRAIN\s+INITIALISATION",
            r"STATIONARY\s+TRAIN\s+INITIALIZATION",
        ],
        "checks": [
            ("Selected Mode", "RM", "Y / N"),
            ("Localisation Status", "Out Loc", "Y / N"),
            ("Stop on STIB", "Localisation becomes Wait Inv", "Y / N"),
            ("Beacon Codes", "Record and compare with approved design", "Record"),
            ("Localisation Status", "Total Loc", "Y / N"),
            ("Mode Available", "CM/AM available as applicable", "Y / N"),
            ("First RB / MTIB", "No Emergency Brake", "Y / N"),
        ],
    },
    "LS03": {
        "id": "ATC-TNC-TRA-LS03",
        "name": "Spacing Stopping Point – Track Circuit",
        "short_name": "Spacing Stopping Point",
        "patterns": [
            r"SPACING\s+STOPPING\s+POINT",
            r"\bSPACING\b.*\bSTOPPING\b",

            # Generic SACEM track-circuit wording:
            # TUC KM T/C
            # TUC KF T/C
            # TUC KN T/C
            # THW SP T/C
            r"\b[A-Z]{2,5}\s+K[A-Z0-9]*\s+T\s*/?\s*C\b",
            r"\b[A-Z]{2,5}\s+S[A-Z0-9]*\s+T\s*/?\s*C\b",
        ],
        "checks": [
            ("Track Circuit Occupied", "Associated variant restrictive", "Y / N"),
            ("Available Mode", "CM/AUTO", "Y / N"),
            ("Localisation Loc Max", "Record", "m"),
            ("Target Distance", "Record", "m"),
            ("Abscissa", "Record", "m"),
            (
                "Localisation Check",
                "Loc Max + Target Distance = Abscissa ± approved tolerance",
                "Y / N",
            ),
            ("OMAP Target Speed", "Equal 0 where applicable", "Y / N"),
            ("Speedometer Target Speed", "Equal 0 where applicable", "Y / N"),
            ("Associated Variant", "Restrictive", "Y / N"),
            ("Track Circuit Free", "Associated variant permissive", "Y / N"),
            ("Target Distance", ">= restrictive condition where applicable", "Y / N"),
            ("OMAP Target Speed", "Record", "kph"),
            ("Speedometer Target Speed", "> 0 where applicable", "kph"),
            ("Associated Variant", "Permissive", "Y / N"),
        ],
    },
    "LS04": {
        "id": "ATC-TNC-TRA-LS04",
        "name": "Special Stopping Point – Signal Without Overlap",
        "short_name": "Special Stopping Point",
        "patterns": [
            r"SPECIAL\s+STOPPING\s+POINT",
            r"\bSSP\b",
            r"SSP\s+DISTANCE",
        ],
        "checks": [
            ("Restrictive Signal", "Associated variant restrictive", "Y / N"),
            ("Available Mode", "CM/AUTO", "Y / N"),
            ("Localisation Loc Max", "Record", "m"),
            ("Target Distance", "Record", "m"),
            ("Abscissa", "Record", "m"),
            ("OMAP Target Speed", "Equal 0 where applicable", "Y / N"),
            ("Permissive Signal", "Associated variant permissive", "Y / N"),
            ("Target Comparison", "Permissive target >= restrictive", "Y / N"),
        ],
    },
    "LS05": {
        "id": "ATC-TNC-TRA-LS05",
        "name": "Complex Stopping Point – Signal With Overlap",
        "short_name": "Complex Stopping Point",
        "patterns": [
            r"COMPLEX\s+STOPPING\s+POINT",
            r"\bCOMPLEX\b.*\bSTOPPING\b.*\bPOINT\b",
            r"\bSIGNAL\b.*\bWITH\b.*\bOVERLAP\b",
        ],
        "checks": [
            ("Signal Red / Overlap Occupied", "Variants restrictive", "Y / N"),
            ("Signal Red / Overlap Free", "Record stopping behaviour", "Record"),
            ("Signal Blue / Overlap Free", "Variants permissive", "Y / N"),
            ("Target Comparison", "Permissive target >= restrictive", "Y / N"),
        ],
    },
    "LS06": {
        "id": "ATC-TNC-TRA-LS06",
        "name": "Stopping Point – Point / Turnout",
        "short_name": "Convergence / Divergence",
        "patterns": [
            r"\bCONVERGENCE\b",
            r"\bDIVERGENCE\b",
            r"\bTURNOUT\b",
            r"POINT\s+(NORMAL|REVERSE|CONTROLLED|UNCONTROLLED)",
            r"POINT\s+(NORMAL|REVERSE)\s+POSITION",
        ],
        "checks": [
            ("Point Uncontrolled", "Associated variant restrictive", "Y / N"),
            ("Available Mode", "CM/AM", "Y / N"),
            ("Loc Max / Target Distance / Abscissa", "Record", "m"),
            ("Point Controlled", "Associated variant permissive", "Y / N"),
            ("Target Comparison", "Controlled >= uncontrolled", "Y / N"),
        ],
    },
    "LS07": {
        "id": "ATC-TNC-TRA-LS07",
        "name": "Stopping Point – End of SACEM",
        "short_name": "End of SACEM",
        "patterns": [
            r"END\s+OF\s+SACEM",
            r"EXIT\s+SACEM",
            r"EXIT\s+SACEM\s+ROUTE",
        ],
        "checks": [
            ("Available Mode Before End of SACEM", "CM/AUTO", "Y / N"),
            ("Loc Max / Target Distance / Abscissa", "Record", "m"),
            ("OMAP Target Speed", "Equal 0 where applicable", "Y / N"),
            ("Beyond End of SACEM", "CM/AM unavailable", "Y / N"),
        ],
    },
    "LS08": {
        "id": "ATC-TNC-TRA-LS08",
        "name": "Station Stopping Point and Door Side Verification",
        "short_name": "Station Stop / Door Side",
        "patterns": [
            r"STATION\s+CHARACTERISTICS",
            r"STATION\s+STOPPING",
            r"PLATFORM\s+STOPPING",
            r"STATION.*PSD",
        ],
        "checks": [
            ("Localisation Status", "Total Loc", "Y / N"),
            ("Available Mode", "CM/AM", "Y / N"),
            ("Selected Mode", "CM", "Y / N"),
            ("Precise Stop", "Record Loc Max and measured distance", "m"),
            ("Door Side", "Correct side enabled", "A / B"),
            ("Stop Short / Overrun", "Within approved tolerance", "Y / N"),
        ],
    },
    "LS09": {
        "id": "ATC-TNC-TRA-LS09",
        "name": "PSD Operation Pre-Test",
        "short_name": "PSD Opening Pre-Test",
        "patterns": [
            r"\bPSD\b",
            r"ALL\s+DOOR\s+CLOSED",
        ],
        "checks": [
            ("Correct Platform Side", "Door side enabled", "Y / N"),
            ("Open Wrong-Side Doors", "PSD / relay not activated", "Y / N"),
            ("Open Correct-Side Doors", "PSD / relay activated", "Y / N"),
            ("All Doors Closed Lost", "Variants restrictive; RM only", "Y / N"),
            ("PIOS / Override Active", "CM/AM and timeout checked", "Y / N"),
            ("Close Correct-Side Doors", "PSD closed and variants permissive", "Y / N"),
        ],
    },
    "LS10": {
        "id": "ATC-TNC-TRA-LS10",
        "name": "Emergency Stop Zone Test",
        "short_name": "Emergency Stop Zone",
        "patterns": [
            r"EMERGENCY\s+ZONE",
            r"EMERGENCY\s+STOP\s+ZONE",
            r"\bESZ\b",
            r"ESA\s+TEMP\s+POINT",
            r"REPEAT\s+ENTRANCE\s+EMERGENCY",
        ],
        "checks": [
            ("ESZ Condition Active", "Associated variant restrictive", "Y / N"),
            ("Loc Max / Target Distance / Abscissa", "Record", "m"),
            ("ESZ Condition Resumed", "Associated variant permissive", "Y / N"),
            ("Inside Restrictive Zone", "CM/AM unavailable", "Y / N"),
            ("End of ESZ", "CM becomes available", "Y / N"),
        ],
    },
    "LS11": {
        "id": "ATC-TNC-TRA-LS11",
        "name": "Change of End Test",
        "short_name": "Change of End",
        "patterns": [
            r"CHANGE\s+OF\s+END",
            r"CHANGE\s+ENDS",
            r"REVERSE\s+SUB-?SECTION",
            r"REVERSE\s+BRANCH",
        ],
        "checks": [
            ("Cab 1 Arrival", "Total Loc and CM/AM available", "Y / N"),
            ("Cab 1 Loc Max / Loc Min", "Record", "m"),
            ("Cab 2 Before Change of End", "Shutdown and distance checked", "Y / N"),
            ("Cab 2 After Change of End", "Total Loc and CM/AM available", "Y / N"),
            ("First RB / MTIB", "No delocalisation / emergency brake", "Y / N"),
        ],
    },
    "LS12": {
        "id": "ATC-TNC-TRA-LS12",
        "name": "Temporary Speed Restriction Test",
        "short_name": "Temporary Speed Restriction",
        "patterns": [
            r"TEMPORARY\s+SPEED\s+RESTRICTION",
            r"\bTSR\b",
        ],
        "checks": [
            ("Track Circuit", "Record selected track circuit", "Record"),
            ("Section", "Record selected section", "Record"),
            ("TSR Value", "Record TSR value", "kph"),
            ("Train Behaviour", "Target speed follows TSR", "Y / N"),
        ],
    },
    "LS13": {
        "id": "ATC-TNC-TRA-LS13",
        "name": "Return Channel Test",
        "short_name": "Return Channel",
        "patterns": [
            r"RETURN\s+CHANNEL",
        ],
        "checks": [
            ("Return Channel Location", "Record location", "Record"),
            ("Return Channel Loop", "Record loop/equipment reference", "Record"),
            ("Trackside Reception", "Train information received", "Y / N"),
        ],
    },
    "LS14": {
        "id": "ATC-TNC-TRA-LS14",
        "name": "End of Shunt Test",
        "short_name": "End of Shunt",
        "patterns": [
            r"END\s+OF\s+SHUNT",
            r"SHUNT\s+ROUTE",
            r"SHUNT\s+TUNNEL",
        ],
        "checks": [
            ("Shunt Route Name", "Record", "Record"),
            ("Step 1 – Begin", "Record branch, Loc Max and target distance", "Record"),
            ("Step 2", "Train in RM", "Y / N"),
            ("Step 3 – End", "Record CM-resume branch and Loc Max", "Record"),
            ("Acceptance", "CM/AM resumes at approved location", "Y / N"),
        ],
    },
}


REGISTER_COLUMNS = [
    "test_code",
    "test_id",
    "test_name",

    # Appendix-A document control fields.
    "trackside_version",
    "atp_version",
    "ato_version",

    # Location and chainage.
    "sector",
    "section",
    "subsection",
    "branch",
    "direction",
    "abscissa_m",
    "absolute_abscissa_m",
    "subsection_start_abscissa_m",
    "inter_singularity_m",

    # Source singularity.
    "row_number",
    "singularity_code",
    "event_name",
    "associated_variant",
    "location_name",

    # Participate / anticipate planning fields.
    "participating_variant",
    "anticipated_variant",
    "participating_subsections",
    "anticipated_subsections",
    "participating_branches",
    "anticipated_branches",

    # Approved participate / anticipate execution-plan values.
    "participating_variant_rank",
    "participating_variant_number",
    "participating_variant_hex",
    "participating_abscissa_m",
    "participating_branch",

    "anticipated_variant_rank",
    "anticipated_variant_number",
    "anticipated_variant_hex",
    "anticipated_abscissa_m",
    "anticipated_branch",

    # Data governance.
    "planning_source",
    "planning_confidence",
    "planning_review_status",

    # Test identification and engineer selection.
    "test_identification_source",
    "selected_for_generation",

    # Source completeness / engineering release control.
    "data_completeness_status",
    "missing_source_documents",
    "generation_eligibility",

    # Test-specific pre-fill fields.
    "track_circuit",
    "signal_reference",
    "point_reference",
    "station_number",
    "platform",
    "return_channel_number",
    "change_of_end_reference",
    "shunt_route_name",
    "tsr_value_kph",

    # Traceability / control.
    "source_page",
    "source_evidence",
    "calculation_log",
    "review_status",
    "remarks",


]

SINGULARITY_COLUMNS = [
    "pdf_page",
    "sector",
    "section",
    "direction",
    "subsection",
    "route",
    "row_number",
    "inter_singularity_m",
    "absolute_abscissa_m",
    "subsection_start_abscissa_m",
    "calculated_local_abscissa_m",
    "singularity_code",
    "singularity_name",
    "associated_variant",
    "calculation_log",
    "source_evidence",
]

VARIANT_COMPOSITION_COLUMNS = [
    "pdf_page",
    "sector",
    "section",
    "direction",
    "subsection",
    "route",
    "rank",
    "participating_rank",
    "anticipated_rank",
    "participating_variants",
    "anticipated_variants",
    "all_variants",
    "source_evidence",
]

TRANSMISSION_CALCULATION_COLUMNS = [
    "pdf_page",
    "sector",
    "section",
    "route_number",
    "route_name",
    "direction",
    "route_branches",
    "anticipated_branches",
    "entry_speed_kph",
    "initialisation_distance_m",
    "running_time_s",
    "dwell_time_s",
    "total_running_time_s",
    "loop_count",
    "message_elements",
    "transmission_time_s",
    "minimum_visibility_invariant_m",
    "minimum_visibility_variant_m",
    "braking_distance_invariant_m",
    "braking_distance_variant_m",
    "total_anticipation_invariant_m",
    "total_anticipation_variant_m",
    "downstream_request_invariant_m",
    "downstream_request_variant_m",
    "current_computed_invariant_m",
    "current_computed_variant_m",
    "comments",
    "source_evidence",
]

INVARIANT_MAPPING_COLUMNS = [
    "pdf_page",
    "loop_reference",
    "direction",
    "sector",
    "section",
    "subsection",
    "variant_number_decimal",
    "variant_number_hex",
    "element_count",
    "tsr_nr_count",
    "branch_length_m",
    "source_evidence",
]

RB_TEST_ID = "ATC-TNC-TRA-TDC01"
RB_TEST_NAME = "RB Test"

RB_TEST_COLUMNS = [
    "pdf_page",
    "subsection",
    "element",
    "description",
    "absolute_chainage_m",
    "local_abscissa_m",
    "acceptance_criteria",
    "beacon_code_reference",
    "remarks",
    "source_evidence",
]

# =============================================================================
# MARKER-PDF CONFIGURATION
# =============================================================================

# Marker-PDF is the only extraction engine used by this application.
USE_MARKER_PDF = True
MARKER_REQUIRED = True

# Optional values: cpu, cuda, mps.
MARKER_DEVICE = os.getenv("MARKER_DEVICE", "").strip()

# Process each page independently to preserve original page references.
MARKER_PAGE_BY_PAGE = True

# Cached converter/model instances must not be used concurrently.
MARKER_CONVERTER_LOCK = threading.RLock()


# =============================================================================
# BASIC HELPERS
# =============================================================================

def safe_text(value: Any) -> str:
    if value is None:
        return ""

    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass

    return str(value).strip()


def normalise_spaces(value: Any) -> str:
    return re.sub(r"\s+", " ", safe_text(value)).strip()


def clean_filename(value: str) -> str:
    value = re.sub(r'[\\/:*?"<>|]', "_", safe_text(value))
    value = re.sub(r"\s+", "_", value)
    return value[:160] or "ATC_Test_Sheet"


def get_file_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def to_float(value: Any) -> Optional[float]:
    """
    Convert OCR / engineering numeric text to float.

    Supported examples:
        1,177.5 -> 1177.5
        46,5    -> 46.5
        40,0    -> 40.0
        -3,125  -> -3.125
        1,962,0 -> 1962.0
        1177    -> 1177.0
    """
    text = safe_text(value)

    if not text:
        return None

    text = (
        text.replace("m", "")
        .replace("M", "")
        .replace(" ", "")
        .strip()
    )

    # Standard English thousands + decimal:
    # 1,177.5 -> 1177.5
    if "." in text:
        text = text.replace(",", "")

    # OCR form with more than one comma:
    # 1,962,0 -> 1962.0
    elif re.fullmatch(r"-?\d{1,3}(?:,\d{3})+,\d+", text):
        parts = text.split(",")
        text = "".join(parts[:-1]) + "." + parts[-1]

    # Decimal-comma only for one/two decimal places:
    # 46,5 -> 46.5
    # 40,0 -> 40.0
    elif re.fullmatch(r"-?\d+,\d{1,2}", text):
        text = text.replace(",", ".")

    # Thousands separator with no decimal:
    # 1,177 -> 1177
    else:
        text = text.replace(",", "")

    try:
        return float(text)
    except ValueError:
        return None


def format_distance(value: Any) -> str:
    numeric = to_float(value)

    if numeric is None:
        return ""

    return f"{numeric:.3f} m"


def normalise_subsection(value: str) -> str:
    match = re.search(
        r"(\d{1,2})\s*[- ]\s*(\d{1,2})\s*[- ]\s*(\d{1,2})",
        safe_text(value),
    )

    if not match:
        return safe_text(value)

    sector, section, subsection = match.groups()

    return f"{int(sector):02d}-{int(section):02d}-{int(subsection)}"

def classify_rb_element(
    singularity_name: Any,
    singularity_code: Any,
) -> Tuple[str, str]:
    """
    Classify singularity rows for RB / beacon test-sheet generation.

    Returns:
        (element_type, description)
    """
    text = normalise_spaces(singularity_name).upper()
    code = safe_text(singularity_code).upper()

    if "SUB SECTION END CHAINED" in text:
        return "EXTREMCHAINEE", "Sub Section End"

    if "SUB SECTION END" in text:
        return "EXTREMSIMPLE", "Sub Section End"

    if "SUB SECTION:" in text:
        return "ENTETESEG", "Sub Section Beginning"

    if "MOVING TRAIN INITIALISATION" in text:
        return "BALISE", "MTIB"

    if "MOVING TRAIN INITIALIZATION" in text:
        return "BALISE", "MTIB"

    if "STATIONARY TRAIN INITIALISATION" in text:
        return "BALISE", "STIB"

    if "STATIONARY TRAIN INITIALIZATION" in text:
        return "BALISE", "STIB"

    if "RELOCALISATION CODE 2" in text:
        return "BALISE", "RB2"

    if "RELOCALIZATION CODE 2" in text:
        return "BALISE", "RB2"

    if "RELOCALISATION CODE 1" in text:
        return "BALISE", "RB1"

    if "RELOCALIZATION CODE 1" in text:
        return "BALISE", "RB1"

    if "RETURN CHANNEL" in text:
        return "RETURN_CHANNEL", "Return Channel"

    if "STATION CHARACTERISTICS" in text:
        return "STATION", "Station Stopping Point"

    if "ASSOCIATED VARIANT" in text:
        return "ARRETSUB", ""

    if code in {"11", "12", "13"}:
        return "ARRETSUB", ""

    return "", ""

def rb_acceptance_criteria(
    element: str,
    description: str,
) -> Tuple[str, str, str]:
    """
    Generic procedure rules only.

    These are procedure-level rules and do not contain fixed station-specific
    values. Exact approved criteria should remain subject to procedure review.
    """
    if element == "ENTETESEG":
        return "NA", "NA", ""

    if element in {"EXTREMSIMPLE", "EXTREMCHAINEE"}:
        return "NA", "NA", ""

    if description == "MTIB":
        return (
            "0 m <= Realignment <= 1 m",
            "",
            "Record code of 1st beacon; Record code of 2nd beacon; "
            "Record wheel calibration",
        )

    if description == "STIB":
        return (
            "0 m <= Realignment <= 1 m",
            "",
            "Record code of 1st beacon; Record code of 2nd beacon; "
            "Record wheel calibration",
        )

    if description == "RB1":
        return (
            "0 m <= Realignment <= 1.5 m",
            "C475",
            "",
        )

    if description == "RB2":
        return (
            "0 m <= Realignment <= 1.5 m",
            "5D13",
            "",
        )

    if element == "ARRETSUB":
        return (
            "-1 m <= (Loc max + Dm) - D <= 2 m",
            "",
            "",
        )

    if element == "STATION":
        return (
            "Verify approved SSP stopping tolerance",
            "",
            "",
        )

    return "", "", ""

def extract_rb_test_points(
    singularities: pd.DataFrame,
) -> pd.DataFrame:
    """
    Create RB-test-sheet rows from extracted singularity schedules.

    No station or sub-section is hard-coded. Every row is generated from
    the uploaded singularity source data.
    """
    records: List[Dict[str, Any]] = []

    if singularities.empty:
        return pd.DataFrame(columns=RB_TEST_COLUMNS)

    for _, row in singularities.iterrows():
        element, description = classify_rb_element(
            row.get("singularity_name"),
            row.get("singularity_code"),
        )

        if not element:
            continue

        if element == "ARRETSUB" and not description:
            description = extract_associated_variant(
                row.get("singularity_name", "")
            )

            if not description:
                description = extract_associated_variant(
                    row.get("source_evidence", "")
                )

        acceptance_criteria, beacon_code, remarks = rb_acceptance_criteria(
            element=element,
            description=description,
        )

        records.append(
            {
                "pdf_page": row.get("pdf_page"),
                "subsection": safe_text(row.get("subsection")),
                "element": element,
                "description": description,
                "absolute_chainage_m": row.get("absolute_abscissa_m"),
                "local_abscissa_m": row.get(
                    "calculated_local_abscissa_m"
                ),
                "acceptance_criteria": acceptance_criteria,
                "beacon_code_reference": beacon_code,
                "remarks": remarks,
                "source_evidence": row.get("source_evidence", ""),
            }
        )

    if not records:
        return pd.DataFrame(columns=RB_TEST_COLUMNS)

    dataframe = pd.DataFrame(records)

    return dataframe.sort_values(
        by=[
            "subsection",
            "absolute_chainage_m",
            "pdf_page",
        ],
        na_position="last",
    ).reset_index(drop=True)


def find_missing_referenced_subsections(
    singularities: pd.DataFrame,
    transmission_calculations: pd.DataFrame,
    invariant_mapping: pd.DataFrame,
) -> List[str]:
    """
    Find sub-sections referenced by route / anticipation information but absent
    from uploaded singularity schedule pages.

    These need additional Appendix J / Subdivision source uploads before an
    engineering test sheet can be automatically completed.
    """
    available_subsections = set()

    if not singularities.empty:
        available_subsections.update(
            safe_text(value)
            for value in singularities["subsection"]
            if safe_text(value)
        )

    if not invariant_mapping.empty:
        available_subsections.update(
            safe_text(value)
            for value in invariant_mapping["subsection"]
            if safe_text(value)
        )

    referenced_subsections = set()

    if not transmission_calculations.empty:
        for branch_column in [
            "route_branches",
            "anticipated_branches",
        ]:
            if branch_column not in transmission_calculations.columns:
                continue

            for branch_list in transmission_calculations[branch_column]:
                for branch in safe_text(branch_list).split(","):
                    parts = safe_text(branch).strip().split("-")

                    if len(parts) == 4:
                        referenced_subsections.add(
                            "-".join(parts[:3])
                        )

    return sorted(
        referenced_subsections - available_subsections,
        key=subsection_sort_key,
    )

def find_invariant_mapping(
    invariant_mapping: pd.DataFrame,
    subsection: str,
) -> Optional[pd.Series]:
    """
    Return a preferred mapping row for a sub-section.

    Where multiple mappings exist, the first source row is retained and the
    final record remains subject to engineering review.
    """
    if invariant_mapping.empty or not subsection:
        return None

    matches = invariant_mapping[
        invariant_mapping["subsection"].eq(subsection)
    ].copy()

    if matches.empty:
        return None

    matches = matches.sort_values(
        by=[
            "pdf_page",
            "variant_number_decimal",
        ],
        na_position="last",
    )

    return matches.iloc[0]

# =============================================================================
# MARKER-PDF EXTRACTION BACKEND
# =============================================================================

def marker_is_installed() -> bool:
    """
    Check whether marker-pdf can be imported.

    Do not silently swallow exceptions. A package can be installed but fail
    during import because of a missing native library, PyTorch incompatibility,
    CUDA issue, or another transitive dependency error.
    """
    try:
        from marker.converters.pdf import PdfConverter  # noqa: F401
        from marker.models import create_model_dict  # noqa: F401
        return True

    except Exception as exc:
        raise RuntimeError(
            "marker-pdf could not be imported. It may be absent, or one of "
            "its dependencies may be unavailable. "
            f"Import error: {type(exc).__name__}: {exc}"
        ) from exc


@st.cache_resource(show_spinner=False)
def get_marker_converter() -> Any:
    from marker.converters.pdf import PdfConverter
    from marker.models import create_model_dict

    config: Dict[str, Any] = {
        "paginate_output": True,

        # Force OCR for scanned/image-heavy engineering schedule pages.
        "force_ocr": True,

        # Avoid returning the full-page raster as only an image reference
        # where OCR text can be produced instead.
        "disable_image_extraction": True,
    }

    if MARKER_DEVICE:
        config["device"] = MARKER_DEVICE

    try:
        return PdfConverter(
            artifact_dict=create_model_dict(),
            config=config,
        )
    except TypeError:
        return PdfConverter(
            artifact_dict=create_model_dict(),
        )


def marker_rendered_to_markdown(rendered: Any) -> str:
    """
    Extract Markdown/text from multiple marker-pdf API versions.

    Different Marker releases return slightly different result objects. This
    compatibility function supports the common variants without tying the
    Streamlit app to only one Marker release.
    """
    if rendered is None:
        return ""

    if isinstance(rendered, str):
        return rendered.strip()

    for attribute_name in [
        "markdown",
        "text",
        "html",
        "output",
    ]:
        value = getattr(rendered, attribute_name, None)

        if isinstance(value, str) and value.strip():
            return value.strip()

    # Marker commonly exposes text_from_rendered().
    try:
        from marker.output import text_from_rendered

        output = text_from_rendered(rendered)

        if isinstance(output, str):
            return output.strip()

        if isinstance(output, tuple) and output:
            first_value = output[0]

            if isinstance(first_value, str):
                return first_value.strip()

    except Exception:
        pass

    return safe_text(rendered)


def marker_text_to_parser_text(markdown_text: str) -> str:
    """
    Convert Marker Markdown into parser-friendly engineering schedule text.

    The existing singularity parser is line-oriented. Marker often produces
    Markdown tables such as:

        | 1 | 0.0 m | 1177.5 | 1 | Sub Section: 9-1-0 |

    This function intentionally keeps each table row on its own line while
    removing Markdown-only symbols. Therefore your existing row parser can
    read the data as:

        1 0.0 m 1177.5 1 Sub Section: 9-1-0

    It does not remove hyphens because they are required for subsection and
    branch identifiers such as 09-01-0-0.
    """
    output_lines: List[str] = []

    for raw_line in safe_text(markdown_text).splitlines():
        line = safe_text(raw_line)

        if not line:
            continue

        # Remove Markdown headings only.
        line = re.sub(r"^\s{0,3}#{1,6}\s*", "", line)

        # Remove common Markdown emphasis marks.
        line = line.replace("**", "")
        line = line.replace("__", "")
        line = line.replace("`", "")

        # Convert Markdown tables into whitespace-separated schedule rows.
        line = re.sub(r"\s*\|\s*", " ", line)

        # Ignore Markdown separator rows such as: --- | --- | ---
        compact_line = re.sub(r"[\s:|_-]", "", line)

        if compact_line == "":
            continue

        # Ignore image links but retain their alt text when useful.
        line = re.sub(
            r"!\[([^\]]*)\]\([^)]+\)",
            r"\1",
            line,
        )

        # Convert ordinary Markdown links to visible link labels.
        line = re.sub(
            r"\[([^\]]+)\]\([^)]+\)",
            r"\1",
            line,
        )

        line = normalise_spaces(line)

        if line:
            output_lines.append(line)

    parser_text = "\n".join(output_lines)

    return repair_ocr_page_text(parser_text)


def create_single_page_pdf_bytes(
    source_document: fitz.Document,
    page_index: int,
) -> bytes:
    """
    Make a one-page PDF for Marker.

    Processing page-by-page has two important benefits for this application:
    1. Every extracted text block keeps its original PDF page number.
    2. Schedule pages, Variant Composition pages and calculation pages are
       not merged into one large Markdown document.
    """
    output_document = fitz.open()

    try:
        output_document.insert_pdf(
            source_document,
            from_page=page_index,
            to_page=page_index,
        )

        return output_document.tobytes(
            garbage=4,
            deflate=True,
        )

    finally:
        output_document.close()


def extract_one_page_with_marker(
    single_page_pdf_bytes: bytes,
    original_page_number: int,
) -> Dict[str, str]:
    """
    Extract one PDF page through Marker.

    A temporary file is used because Marker PdfConverter normally expects a
    file path rather than raw uploaded bytes.
    """
    converter = get_marker_converter()

    temporary_path = ""

    try:
        with tempfile.NamedTemporaryFile(
            suffix=f"_page_{original_page_number}.pdf",
            delete=False,
        ) as temporary_file:
            temporary_file.write(single_page_pdf_bytes)
            temporary_path = temporary_file.name

        with MARKER_CONVERTER_LOCK:
            rendered = converter(temporary_path)

        marker_markdown = marker_rendered_to_markdown(rendered)

        parser_text = marker_text_to_parser_text(marker_markdown)

        audit_text = "\n".join(
            [
                "=" * 100,
                f"MARKER-PDF OUTPUT - ORIGINAL PDF PAGE {original_page_number}",
                "=" * 100,
                "",
                "----- RAW MARKER MARKDOWN / TEXT -----",
                marker_markdown or "[NO MARKER TEXT EXTRACTED]",
                "",
                "----- PARSER-NORMALISED MARKER TEXT -----",
                parser_text or "[NO PARSER TEXT EXTRACTED]",
            ]
        )

        return {
            "parser_text": parser_text,
            "marker_markdown": marker_markdown,
            "audit_text": audit_text,
        }

    finally:
        if temporary_path:
            try:
                Path(temporary_path).unlink(missing_ok=True)
            except Exception:
                pass


@st.cache_data(show_spinner=False, max_entries=4)
def extract_pdf_text_pages_with_marker(
    pdf_bytes: bytes,
) -> Tuple[List[str], List[Dict[str, Any]]]:
    """
    Extract every page individually with Marker-PDF.

    This is slower than whole-document conversion, but source page references
    remain reliable for engineering traceability.
    """
    source_document = fitz.open(
        stream=pdf_bytes,
        filetype="pdf",
    )

    pages: List[str] = []
    extracted_pages: List[Dict[str, Any]] = []

    try:
        for page_index in range(source_document.page_count):
            page_number = page_index + 1

            single_page_pdf = create_single_page_pdf_bytes(
                source_document=source_document,
                page_index=page_index,
            )

            marker_result = extract_one_page_with_marker(
                single_page_pdf_bytes=single_page_pdf,
                original_page_number=page_number,
            )

            parser_text = safe_text(
                marker_result.get("parser_text", "")
            )

            audit_text = safe_text(
                marker_result.get("audit_text", "")
            )

            pages.append(parser_text)

            extracted_pages.append(
                {
                    "page_number": page_number,
                    "extraction_method": "Marker-PDF Only",
                    "text": parser_text,
                    "marker_markdown": safe_text(
                        marker_result.get("marker_markdown", "")
                    ),
                    "audit_text": audit_text,
                }
            )

    finally:
        source_document.close()

    return pages, extracted_pages


@st.cache_data(show_spinner=False, max_entries=4)
def extract_pdf_text_pages(
    pdf_bytes: bytes,
) -> Tuple[List[str], List[Dict[str, Any]]]:
    """
    Marker-PDF-only extraction entry point.
    """
    marker_is_installed()

    try:
        return extract_pdf_text_pages_with_marker(pdf_bytes)

    except Exception as exc:
        raise RuntimeError(
            "Marker-PDF extraction failed. No fallback extraction engine is "
            "configured because this application is Marker-PDF only. "
            f"Underlying error: {type(exc).__name__}: {exc}"
        ) from exc

# =============================================================================
# SOURCE PAGE IDENTIFICATION
# =============================================================================

# =============================================================================
# PAGE TYPE IDENTIFICATION
# =============================================================================
def compact_ocr_text(value: Any) -> str:
    """
    Create compact uppercase text for robust heading matching.

    The name is retained for compatibility with existing parsers, although
    Marker-PDF is now the sole extraction engine.
    """
    return re.sub(
        r"[^A-Z0-9]+",
        "",
        safe_text(value).upper(),
    )


def make_spaced_word_pattern(word: str) -> str:
    clean_word = re.sub(r"[^A-Z0-9]", "", word.upper())

    if not clean_word:
        return r"$^"

    return (
        r"(?<![A-Z0-9])"
        + r"[\s._|/-]*".join(
            re.escape(character)
            for character in clean_word
        )
        + r"(?![A-Z0-9])"
    )


def repair_known_ocr_headings(text: str) -> str:
    """
    Conservative heading repair retained for imperfect Marker extraction.
    """
    repaired = safe_text(text)

    repairs = {
        "SINGULARITIES": "SINGULARITIES",
        "SINGULARITY": "SINGULARITY",
        "SAFETYVARIANTS": "SAFETY VARIANTS",
        "SAFETYVARIANTSMESSAGE": "SAFETY VARIANTS MESSAGE",
        "SAFETYVARIANTSMESSAGES": "SAFETY VARIANTS MESSAGES",
        "VARIANTSCOMPOSITION": "VARIANTS COMPOSITION",
        "VARIANTCOMPOSITION": "VARIANT COMPOSITION",
        "TRANSMISSIONTIME": "TRANSMISSION TIME",
        "ANTICIPATIONDISTANCE": "ANTICIPATION DISTANCE",
        "SUBSECTION": "SUB SECTION",
        "SUBSECT": "SUB-SECT.",
        "INTERSINGUL": "INTER SINGUL.",
        "TESTABSC": "TEST ABSC.",
        "NORMALDIRECTION": "NORMAL DIRECTION",
        "UPTRACK": "UP TRACK",
        "DOWNTRACK": "DOWN TRACK",
        "DNTRACK": "DN TRACK",
        "SPACINGSTOPPINGPOINT": "SPACING STOPPING POINT",
        "SPECIALSTOPPINGPOINT": "SPECIAL STOPPING POINT",
        "COMPLEXSTOPPINGPOINT": "COMPLEX STOPPING POINT",
        "MOVINGTRAININITIALISATION": "MOVING TRAIN INITIALISATION",
        "MOVINGTRAININITIALIZATION": "MOVING TRAIN INITIALIZATION",
        "STATIONARYTRAININITIALISATION": "STATIONARY TRAIN INITIALISATION",
        "STATIONARYTRAININITIALIZATION": "STATIONARY TRAIN INITIALIZATION",
        "EMERGENCYZONE": "EMERGENCY ZONE",
        "RETURNCHANNEL": "RETURN CHANNEL",
        "EXITSACEMROUTE": "EXIT SACEM ROUTE",
        "SUBSECTIONEND": "SUB SECTION END",
        "ASSOCIATEDVARIANT": "ASSOCIATED VARIANT",
        "ASSOCIATEDVARIANTS": "ASSOCIATED VARIANTS",
        "FIXEDCHARACTERISTICS": "FIXED CHARACTERISTICS",
        "STATIONCHARACTERISTICS": "STATION CHARACTERISTICS",
        "CURRENTCOMPUTED": "CURRENT COMPUTED",
    }

    for compact_word, replacement in repairs.items():
        repaired = re.sub(
            make_spaced_word_pattern(compact_word),
            replacement,
            repaired,
            flags=re.IGNORECASE,
        )

    return repaired


def repair_ocr_page_text(text: str) -> str:
    """
    Compatibility name retained for downstream parsing.

    Applies conservative cleanup to Marker-PDF output.
    """
    repaired_lines: List[str] = []

    for raw_line in safe_text(text).splitlines():
        line = normalise_spaces(raw_line)

        if not line:
            continue

        line = repair_known_ocr_headings(line)
        line = re.sub(r"\s+:", ":", line)
        line = re.sub(r"\(\s+", "(", line)
        line = re.sub(r"\s+\)", ")", line)

        repaired_lines.append(line)

    return "\n".join(repaired_lines)

def is_singularity_schedule_page(page_text: str) -> bool:
    """
    Detect Singularities schedule pages, including pages where the word
    SINGULARITIES was lost or badly OCR'd.

    The source PDF pages 1-7 are identified by schedule content, not only by
    one heading.
    """
    upper = normalise_spaces(page_text).upper()
    compact = compact_ocr_text(page_text)

    has_line_lar = "LINELAR" in compact

    has_sector_section = (
        "SECTOR" in compact
        and "SECTION" in compact
    )

    has_schedule_heading = any(
        marker in compact
        for marker in [
            "SINGULARITIES",
            "SINGULARITY",
            "SUBSECTIONHEADING",
            "SUBSECTION",
            "FIRSTVARIANTRANK",
        ]
    )

    has_schedule_content = any(
        marker in compact
        for marker in [
            "ASSOCIATEDVARIANT",
            "ASSOCIATEDVARIANTS",
            "BEACONTYPE",
            "FIXEDCHARACTERISTICS",
            "COMPENSATEDGRADIENT",
            "GRADIENTVARIATION",
            "SPACINGSTOPPINGPOINT",
            "SPECIALSTOPPINGPOINT",
            "PERMANENTSPEEDRESTRICTION",
            "MOVINGTRAININITIALISATION",
            "MOVINGTRAININITIALIZATION",
            "ESATEMPPOINT",
            "SUBSECTIONEND",
            "EXITSACEMROUTE",
            "REVERSESUBSECTION",
            "RETURNCHANNEL",
        ]
    )

    has_chainage = bool(
        re.search(
            r"\b-?\d{1,4}(?:,\d{3})?\.\d+\b",
            upper,
        )
    )

    is_transmission = (
        "TRANSMISSIONTIME" in compact
        and "ANTICIPATIONDISTANCE" in compact
    )

    is_variant = (
        "SAFETYVARIANTS" in compact
        or "VARIANTSCOMPOSITION" in compact
    )

    is_invariant = any(
        marker in compact
        for marker in [
            "INVARIANTSEMISSION",
            "EMISSIONONLOOP",
            "INVARIANTMESSAGES",
        ]
    )

    return (
        has_line_lar
        and has_sector_section
        and has_chainage
        and (has_schedule_heading or has_schedule_content)
        and not is_transmission
        and not is_variant
        and not is_invariant
    )


def is_transmission_calculation_page(page_text: str) -> bool:
    """
    Identify pages such as Appendix J pages 22 to 27:

        Transmission time and anticipation distance calculation sheet

    These pages contain route branches, anticipated branches, speed,
    transmission time and calculated anticipation distances.
    """
    upper = normalise_spaces(page_text).upper()

    required_markers = [
        "TRANSMISSION TIME",
        "ANTICIPATION DISTANCE",
    ]

    route_markers = [
        "FIRST ROUTE",
        "SECOND ROUTE",
        "THIRD ROUTE",
        "ANTICIPATED BRANCHES",
    ]

    return (
        all(marker in upper for marker in required_markers)
        and any(marker in upper for marker in route_markers)
    )

def is_variant_composition_page(page_text: str) -> bool:
    """
    Detect Variant Composition / Safety Variants Messages pages.

    Do not require the exact word RANK because OCR commonly loses it.
    """
    compact = compact_ocr_text(page_text)

    has_variant_heading = any(
        marker in compact
        for marker in [
            "SAFETYVARIANTS",
            "SAFETYVARIANTSMESSAGE",
            "SAFETYVARIANTSMESSAGES",
            "VARIANTSCOMPOSITION",
            "VARIANTCOMPOSITION",
        ]
    )

    has_subsection = bool(
        re.search(
            r"\b\d{1,2}\s*[- ]\s*\d{1,2}\s*[- ]\s*\d{1,2}\b",
            page_text,
        )
    )

    has_variant_content = any(
        marker in compact
        for marker in [
            "TUC",
            "THW",
            "TCE",
            "PEP",
            "PSD",
            "STATION",
            "POINT",
            "EMERGENCY",
            "TC",
            "RP",
            "NP",
            "SIG",
        ]
    )

    is_transmission = (
        "TRANSMISSIONTIME" in compact
        and "ANTICIPATIONDISTANCE" in compact
    )

    is_singularity = (
        "LINELAR" in compact
        and (
            "SINGULARITIES" in compact
            or "SUBSECTIONHEADING" in compact
        )
    )

    is_invariant = any(
        marker in compact
        for marker in [
            "INVARIANTSEMISSION",
            "EMISSIONONLOOP",
            "INVARIANTMESSAGES",
        ]
    )

    return (
        has_variant_heading
        and has_subsection
        and has_variant_content
        and not is_transmission
        and not is_singularity
        and not is_invariant
    )


def page_metadata(page_text: str) -> Dict[str, str]:
    text = normalise_spaces(page_text)

    sector_match = re.search(
        r"\bSECTOR\s*[: ,]*\s*(\d{1,2})",
        text,
        flags=re.IGNORECASE,
    )

    section_match = re.search(
        r"\bSECTION\s*[: ,]*\s*(\d{1,2})",
        text,
        flags=re.IGNORECASE,
    )

    direction = ""

    if re.search(r"\bUP\s+TRACK\b", text, flags=re.IGNORECASE):
        direction = "Up"
    elif re.search(r"\b(?:DN|DOWN)\s+TRACK\b", text, flags=re.IGNORECASE):
        direction = "Down"

    return {
        "sector": f"{int(sector_match.group(1)):02d}" if sector_match else "",
        "section": f"{int(section_match.group(1)):02d}" if section_match else "",
        "direction": direction,
    }


# =============================================================================
# EVENT EXTRACTION
# =============================================================================

# =============================================================================
# SUB-SECTION AND BRANCH IDENTIFIERS
# =============================================================================

def normalise_subsection_parts(
    sector: str,
    section: str,
    subsection: str,
) -> str:
    """
    Standard format:

        09-01-0
        09-03-1
    """
    return (
        f"{int(sector):02d}-"
        f"{int(section):02d}-"
        f"{int(subsection)}"
    )


def normalise_branch_parts(
    sector: str,
    section: str,
    subsection: str,
    branch: str,
) -> str:
    """
    Standard full branch format:

        09-01-0-0
        09-03-0-2
        14-04-1-4
    """
    return (
        f"{int(sector):02d}-"
        f"{int(section):02d}-"
        f"{int(subsection)}-"
        f"{int(branch)}"
    )


def extract_explicit_subsection_reference(text: str) -> str:
    """
    Extract a subsection only when explicitly prefixed by 'Sub Section'.

    Valid source examples:
        Sub Section : 9-1-0
        Sub Section: 09-01-1
        Sub-section 09-01-2 / 65 kHz
        Sub Section : 09-01-1-0

    Returned values:
        09-01-0
        09-01-1
        09-01-2

    The fourth component is deliberately ignored because it is a branch
    reference, not the subsection identifier.
    """
    text = normalise_spaces(text)

    match = re.search(
        r"\bSUB\s*-?\s*SECTION"
        r"(?:\s+(?:NUMBER|NO\.?))?"
        r"\s*[:=]?\s*"
        r"(?P<sector>\d{1,2})\s*[- ]\s*"
        r"(?P<section>\d{1,2})\s*[- ]\s*"
        r"(?P<subsection>\d{1,2})"
        r"(?:\s*[- ]\s*\d{1,2})?",
        text,
        flags=re.IGNORECASE,
    )

    if not match:
        return ""

    try:
        return normalise_subsection_parts(
            sector=match.group("sector"),
            section=match.group("section"),
            subsection=match.group("subsection"),
        )
    except ValueError:
        return ""


def extract_branch_references(text: str) -> List[str]:
    """
    Extract four-part branch identifiers.

    Source examples:
        09-01-0-0, 09-01-1-0, 09-01-2-0
        09-03-0-0, 09-03-0-2, 09-03-0-3
        14-04-1-4

    Returned:
        [
            '09-01-0-0',
            '09-01-1-0',
            '09-01-2-0',
        ]
    """
    text = normalise_spaces(text)

    matches = re.finditer(
        r"\b"
        r"(?P<sector>\d{1,2})\s*[- ]\s*"
        r"(?P<section>\d{1,2})\s*[- ]\s*"
        r"(?P<subsection>\d{1,2})\s*[- ]\s*"
        r"(?P<branch>\d{1,2})"
        r"\b",
        text,
        flags=re.IGNORECASE,
    )

    results: List[str] = []

    for match in matches:
        try:
            branch_reference = normalise_branch_parts(
                sector=match.group("sector"),
                section=match.group("section"),
                subsection=match.group("subsection"),
                branch=match.group("branch"),
            )
        except ValueError:
            continue

        if branch_reference not in results:
            results.append(branch_reference)

    return results


def extract_subsection_reference(text: str) -> str:
    """
    Compatibility wrapper.

    Existing code may still call extract_subsection_reference(). It now only
    returns explicitly labelled Sub Section values and will not accidentally
    interpret K.P., rank, document number or OCR noise as a subsection.
    """
    return extract_explicit_subsection_reference(text)


def extract_associated_variant(text: str) -> str:
    match = re.search(
        r"ASSOCIATED\s+VARIANTS?"
        r"(?:\s+NUMBER)?\s*[:=]?\s*"
        r"(.+?)"
        r"(?="
        r"$|"
        r"RANK\s+OF\s+FIRST|"
        r"NUMBER\s+OF\s+ANTICIPATED|"
        r"SUB\s*-?\s*SECTION|"
        r"BEACON\s+TYPE|"
        r"VALUE\s+OF|"
        r"SSP\s+DISTANCE|"
        r"FIXED\s+CHARACTERISTICS"
        r")",
        normalise_spaces(text),
        flags=re.IGNORECASE,
    )

    if not match:
        return ""

    value = normalise_spaces(match.group(1)).strip("() ")

    return value[:500]


def extract_location_name(text: str) -> str:
    patterns = [
        r"RETURN\s+CHANNEL\s*(?:NUMBER)?\s*[:=]?\s*[A-Z0-9/_ -]+",
        r"(?:SIGNAL|SIG)\s*(?:NO\.?|NUMBER)?\s*[:=]?\s*[A-Z0-9/_ -]+",
        r"(?:POINT|TURNOUT)\s*(?:NO\.?|NUMBER)?\s*[:=]?\s*[A-Z0-9/_ -]+",
        r"(?:TRACK\s*CIRCUIT|T/C)\s*(?:NO\.?|NUMBER)?\s*[:=]?\s*[A-Z0-9/_ -]+",
        r"ESA\s+TEMP\s+POINT\s*\d+",
        r"EMERGENCY\s+ZONE\s+ENDS",
    ]

    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)

        if match:
            return normalise_spaces(match.group(0))

    return ""

def extract_return_channel_number(text: str) -> str:
    match = re.search(
        r"\bRETU?R?N\s+CHANNEL\s+(?:NUMBER\s*)?[:=]?\s*(\d+)",
        safe_text(text),
        flags=re.IGNORECASE,
    )

    return match.group(1) if match else ""


def extract_station_number(text: str) -> str:
    match = re.search(
        r"\bSTATION\s*:\s*(\d+)",
        safe_text(text),
        flags=re.IGNORECASE,
    )

    return match.group(1) if match else ""


def extract_track_circuit_reference(text: str) -> str:
    match = re.search(
        r"\b([A-Z]{2,5}\s+[A-Z0-9]{1,8}\s+T\s*/?\s*C)\b",
        safe_text(text).upper(),
    )

    return normalise_spaces(match.group(1)) if match else ""


def extract_change_of_end_reference(text: str) -> str:
    match = re.search(
        r"("
        r"CHANGE\s+OF\s+ENDS?.{0,300}|"
        r"REVERSE\s+SUB\s*-?\s*SECTION.{0,300}"
        r")",
        safe_text(text),
        flags=re.IGNORECASE,
    )

    return normalise_spaces(match.group(1)) if match else ""
def extract_route_reference(text: str) -> str:
    """
    Extract route / route name from Variant Composition or schedule pages.

    Examples supported:
        Route: ABC
        Route Name = ABC
        Route No. 12
        Shunt Route XYZ
    """
    patterns = [
        r"\bROUTE\s+NAME\s*[:=]?\s*([A-Z0-9/_ -]+)",
        r"\bROUTE\s+NO\.?\s*[:=]?\s*([A-Z0-9/_ -]+)",
        r"\bROUTE\s*[:=]\s*([A-Z0-9/_ -]+)",
        r"\bSHUNT\s+ROUTE\s*[:=]?\s*([A-Z0-9/_ -]+)",
    ]

    for pattern in patterns:
        match = re.search(pattern, normalise_spaces(text), flags=re.IGNORECASE)

        if match:
            return normalise_spaces(match.group(1)).strip(" -:")

    return ""


def extract_rank_value(text: str, rank_type: str = "") -> str:
    """
    Extract a rank value from Variant Composition pages.

    Supports wording such as:
        Rank: 4
        Rank of First Participating Variant: 4
        Rank of First Anticipated Variant: 7
        Number of Anticipated Variants: 3
    """
    type_expression = ""

    if rank_type:
        type_expression = rf"(?:{rank_type}\s+)?"

    patterns = [
        rf"\bRANK\s+(?:OF\s+)?(?:FIRST\s+)?{type_expression}"
        rf"(?:VARIANT\s+)?(?:NUMBER\s*)?[:=]?\s*(\d+)",

        rf"\b{type_expression}RANK\s*[:=]?\s*(\d+)",

        rf"\bNUMBER\s+OF\s+{type_expression}VARIANTS?\s*[:=]?\s*(\d+)",
    ]

    for pattern in patterns:
        match = re.search(pattern, normalise_spaces(text), flags=re.IGNORECASE)

        if match:
            return safe_text(match.group(1))

    return ""


def extract_variants_by_type(text: str, variant_type: str) -> str:
    """
    Extract variant references such as:

        Participating Variants: TUC KM T/C, TUC KF T/C
        Anticipated Variants = 15.4 / 15.5
    """
    pattern = (
        rf"\b{variant_type}\s+VARIANTS?"
        rf"(?:\s+(?:NUMBER|NO\.?))?"
        rf"\s*[:=]?\s*"
        rf"(.+?)"
        rf"(?="
        rf"$|"
        rf"RANK\b|"
        rf"NUMBER\s+OF\b|"
        rf"SUB\s*-?\s*SECTION\b|"
        rf"ROUTE\b|"
        rf"FIXED\s+CHARACTERISTICS\b|"
        rf"ASSOCIATED\s+VARIANTS?\b"
        rf")"
    )

    match = re.search(
        pattern,
        normalise_spaces(text),
        flags=re.IGNORECASE,
    )

    if not match:
        return ""

    return normalise_spaces(match.group(1)).strip("() ,;:-")[:500]


def infer_event_name(text: str) -> str:
    upper = text.upper()

    labels = [
        ("SPACING STOPPING POINT", "Spacing Stopping Point"),
        ("SPECIAL STOPPING POINT", "Special Stopping Point"),
        ("COMPLEX STOPPING POINT", "Complex Stopping Point"),
        ("EMERGENCY ZONE", "Emergency Stop Zone"),
        ("ESA TEMP POINT", "Emergency Stop Zone"),
        ("RETURN CHANNEL", "Return Channel"),
        ("MOVING TRAIN INITIALISATION", "MTIB"),
        ("MOVING TRAIN INITIALIZATION", "MTIB"),
        ("STATIONARY TRAIN INITIALISATION", "STIB"),
        ("STATIONARY TRAIN INITIALIZATION", "STIB"),
        ("CHANGE OF END", "Change of End"),
        ("REVERSE SUBSECTION", "Change of End"),
        ("END OF SACEM", "End of SACEM"),
        ("EXIT SACEM", "End of SACEM"),
        ("END OF SHUNT", "End of Shunt"),
        ("CONVERGENCE", "Convergence"),
        ("DIVERGENCE", "Divergence"),
        ("TURNOUT", "Turnout"),
        ("STATION CHARACTERISTICS", "Station Stopping Point"),
        ("TEMPORARY SPEED RESTRICTION", "Temporary Speed Restriction"),
    ]

    for phrase, label in labels:
        if phrase in upper:
            return label

    track_circuit_match = re.search(
        r"\b([A-Z]{2,5}\s+[KS][A-Z0-9]*\s+T\s*/?\s*C)\b",
        upper,
    )

    if track_circuit_match:
        return track_circuit_match.group(1)

    return "Subdivision Event"


def identify_tests(source_text: str) -> List[str]:
    detected: List[str] = []

    for test_code, test_rule in TEST_RULES.items():
        if any(
            re.search(pattern, source_text, flags=re.IGNORECASE)
            for pattern in test_rule["patterns"]
        ):
            detected.append(test_code)

    return list(dict.fromkeys(detected))


def parse_singularity_row(line: str) -> Optional[Dict[str, Any]]:
    """
    Parse a SACEM Singularities schedule row.

    Supports OCR text and Marker table extraction.

    Typical source row:
        13 1 14.0 m 1460.0 15.1 Beacon type...

    Typical Marker Markdown table row:
        | 13 | 1 | 14.0 m | 1460.0 | 15.1 | Beacon type... |
    """
    text = safe_text(line)

    # Marker commonly returns Markdown table separators.
    text = text.replace("**", "")
    text = text.replace("`", "")
    text = re.sub(r"\s*\|\s*", " ", text)
    text = normalise_spaces(text)

    # Reject Markdown separator rows.
    if not text or re.fullmatch(r"[-:\s]+", text):
        return None

    # Must begin with a schedule row number.
    row_match = re.match(r"^\s*(\d{1,3})\b", text)

    if not row_match:
        return None

    row_number = row_match.group(1)
    remainder = text[row_match.end():].strip()

    numeric_matches = list(
        re.finditer(
            r"(?<![A-Z0-9])"
            r"-?\d[\d,]*(?:\.\d+)?"
            r"(?![A-Z0-9])",
            remainder,
            flags=re.IGNORECASE,
        )
    )

    if len(numeric_matches) < 3:
        return None

    numeric_values: List[Tuple[float, str, int, int]] = []

    for match in numeric_matches:
        value = to_float(match.group(0))

        if value is None:
            continue

        numeric_values.append(
            (
                value,
                match.group(0),
                match.start(),
                match.end(),
            )
        )

    if len(numeric_values) < 3:
        return None

    kp_index: Optional[int] = None

    for index, (value, raw, start, end) in enumerate(numeric_values):
        if abs(value) >= 20 and index + 1 < len(numeric_values):
            next_value = numeric_values[index + 1][0]

            # SACEM singularity codes are normally 1, 2, 9, 10, 11,
            # 15.1, 15.7, etc.
            if -1 <= next_value <= 30:
                kp_index = index
                break

    if kp_index is None:
        return None

    absolute_abscissa = numeric_values[kp_index][0]
    singularity_code = numeric_values[kp_index + 1][1]

    inter_singularity: Optional[float] = None

    if kp_index >= 1:
        inter_candidate = numeric_values[kp_index - 1][0]

        if -1000 <= inter_candidate <= 1000:
            inter_singularity = inter_candidate

    code_end_position = numeric_values[kp_index + 1][3]
    remaining = remainder[code_end_position:].strip(" ,;:-|")

    return {
        "row_number": row_number,
        "inter_singularity_m": inter_singularity,
        "abscissa_m": absolute_abscissa,
        "singularity_code": singularity_code,
        "remaining": normalise_spaces(remaining),
    }


def calculate_local_abscissa(
    absolute_abscissa_m: Optional[float],
    subsection_start_abscissa_m: Optional[float],
    subsection: str,
) -> Tuple[Optional[float], str]:
    """
    Calculate local test-sheet abscissa.

    Example:
        Event schedule chainage:          1788.0 m
        Sub-section start chainage:       1611.4 m
        Local abscissa:                    176.6 m

        1788.0 - 1611.4 = 176.6 m
    """
    if absolute_abscissa_m is None:
        return None, "Calculation unavailable: event absolute chainage is missing."

    if subsection_start_abscissa_m is None:
        return (
            None,
            "Calculation unavailable: current sub-section start chainage "
            "was not detected before this event.",
        )

    local_abscissa = round(
        absolute_abscissa_m - subsection_start_abscissa_m,
        3,
    )

    log = (
        f"Sub-section {subsection or 'not stated'} local abscissa calculation: "
        f"{absolute_abscissa_m:.3f} m - "
        f"{subsection_start_abscissa_m:.3f} m = "
        f"{local_abscissa:.3f} m."
    )

    if local_abscissa < -0.001:
        log += (
            " WARNING: negative result. Check OCR order, direction, "
            "branch context and sub-section boundary."
        )

    return local_abscissa, log

# =============================================================================
# TRANSMISSION / ANTICIPATION CALCULATION HELPERS
# =============================================================================

def extract_number_after_label(
    text: str,
    label_pattern: str,
) -> Optional[float]:
    """
    Extract one numerical value following a label.

    Example:
        Entry speed : Ve = 135 km/h
        Initialisation distance at 22 km/h = 160 m
    """
    match = re.search(
        label_pattern
        + r"\s*[:=]?\s*"
        + r"(-?\d+(?:[,.]\d+)?)",
        normalise_spaces(text),
        flags=re.IGNORECASE,
    )

    if not match:
        return None

    return to_float(match.group(1))


def extract_two_numbers_after_label(
    text: str,
    label_pattern: str,
) -> Tuple[Optional[float], Optional[float]]:
    """
    Extract invariant / variant value pairs.

    Example:
        Minimum visibility distance 1,047 m 188 m

    Returns:
        (1047.0, 188.0)
    """
    match = re.search(
        label_pattern
        + r"\s*[:=]?\s*"
        + r"(-?\d+(?:[,.]\d+)?)\s*m?"
        + r"\s+"
        + r"(-?\d+(?:[,.]\d+)?)\s*m?",
        normalise_spaces(text),
        flags=re.IGNORECASE,
    )

    if not match:
        return None, None

    return (
        to_float(match.group(1)),
        to_float(match.group(2)),
    )


def extract_singularities_table(pages: List[str]) -> pd.DataFrame:
    """
    Extract all singularity schedule rows.

    Local Abscissa:
        Absolute K.P. - Sub-section Start K.P.

    A subsection start is accepted only when the actual schedule row contains
    the explicit text 'Sub Section'. Context lines are not used to establish
    a new subsection because they can cause incorrect OCR matches.
    """
    records: List[Dict[str, Any]] = []

    for page_number, page_text in enumerate(pages, start=1):
        if not is_singularity_schedule_page(page_text):
            continue

        metadata = page_metadata(page_text)

        lines = [
            normalise_spaces(line)
            for line in page_text.splitlines()
            if normalise_spaces(line)
        ]

        current_subsection = ""
        current_route = ""
        current_subsection_start_abscissa: Optional[float] = None

        for line_index, line in enumerate(lines):
            parsed_row = parse_singularity_row(line)

            if parsed_row is None:
                continue

            context_start = max(0, line_index - 2)
            context_end = min(len(lines), line_index + 4)

            context = normalise_spaces(
                " ".join(lines[context_start:context_end])
            )

            # Only use the actual schedule row to establish a new subsection.
            explicit_subsection = extract_explicit_subsection_reference(line)

            if explicit_subsection:
                current_subsection = explicit_subsection

                # The K.P. of a 'Sub Section' schedule row is local zero.
                current_subsection_start_abscissa = parsed_row["abscissa_m"]

            detected_route = extract_route_reference(
                f"{line} {context}"
            )

            if detected_route:
                current_route = detected_route

            local_abscissa, calculation_log = calculate_local_abscissa(
                absolute_abscissa_m=parsed_row["abscissa_m"],
                subsection_start_abscissa_m=current_subsection_start_abscissa,
                subsection=current_subsection,
            )

            sector = metadata["sector"]
            section = metadata["section"]

            if current_subsection:
                subsection_parts = current_subsection.split("-")

                if len(subsection_parts) == 3:
                    sector = subsection_parts[0]
                    section = subsection_parts[1]

            singularity_name = parsed_row["remaining"]

            records.append(
                {
                    "pdf_page": page_number,
                    "sector": sector,
                    "section": section,
                    "direction": metadata["direction"],
                    "subsection": current_subsection,
                    "route": current_route,
                    "row_number": parsed_row["row_number"],
                    "inter_singularity_m": parsed_row[
                        "inter_singularity_m"
                    ],
                    "absolute_abscissa_m": parsed_row["abscissa_m"],
                    "subsection_start_abscissa_m": (
                        current_subsection_start_abscissa
                    ),
                    "calculated_local_abscissa_m": local_abscissa,
                    "singularity_code": parsed_row["singularity_code"],
                    "singularity_name": singularity_name,
                    "associated_variant": extract_associated_variant(
                        f"{line} {context}"
                    ),
                    "calculation_log": calculation_log,
                    "source_evidence": context[:MAX_EVIDENCE_LENGTH],
                }
            )

    if not records:
        return pd.DataFrame(columns=SINGULARITY_COLUMNS)

    dataframe = pd.DataFrame(records)

    dataframe = dataframe.drop_duplicates(
        subset=[
            "pdf_page",
            "row_number",
            "absolute_abscissa_m",
            "singularity_code",
        ]
    )

    dataframe = dataframe.sort_values(
        by=[
            "sector",
            "section",
            "subsection",
            "pdf_page",
            "absolute_abscissa_m",
        ],
        na_position="last",
    ).reset_index(drop=True)

    return dataframe[SINGULARITY_COLUMNS]

def parse_variant_visual_row(
    line: str,
) -> Optional[Dict[str, str]]:
    """
    Parse OCR or Marker-extracted rows from Variant Composition tables.

    Examples:
        0 09-01-0 TUC KF T/C
        | 0 | 09-01-0 | TUC KF T/C |
        14 09-03-0 TUC DN TCL PEP(1) ...
    """
    text = safe_text(line)

    # Normalise Marker Markdown table rows.
    text = text.replace("**", "")
    text = text.replace("`", "")
    text = re.sub(r"\s*\|\s*", " ", text)
    text = normalise_spaces(text)

    if not text or re.fullmatch(r"[-:\s]+", text):
        return None

    match = re.match(
        r"^(?P<rank>\d{1,2})\s+"
        r"(?:(?P<subsection>\d{1,2}\s*-\s*\d{1,2}\s*-\s*\d{1,2})\s+)?"
        r"(?P<variant>.+)$",
        text,
        flags=re.IGNORECASE,
    )

    if not match:
        return None

    rank = safe_text(match.group("rank"))
    subsection_raw = safe_text(match.group("subsection"))
    variant = normalise_spaces(match.group("variant"))

    variant_upper = variant.upper()

    if not variant or variant_upper in {
        "VARIANTS COMPOSITION",
        "VARIANT COMPOSITION",
        "ANTIC DIST",
        "ANTIC. DIST",
        "SUB SECT",
        "SUB-SECT",
        "RANK",
        "P",
        "A",
    }:
        return None

    has_variant_signal = any(
        marker in variant_upper
        for marker in [
            "TUC",
            "THW",
            "TCE",
            "STATION",
            "PEP",
            "PSD",
            "POINT",
            "ESA",
            "SP",
            "T/C",
            "RP",
            "NP",
            "REPEAT",
            "EMERGENCY",
            "SIG",
        ]
    )

    if not has_variant_signal:
        return None

    subsection = ""

    if subsection_raw:
        try:
            parts = re.split(r"\s*-\s*", subsection_raw)

            subsection = normalise_subsection_parts(
                parts[0],
                parts[1],
                parts[2],
            )
        except (ValueError, IndexError):
            subsection = ""

    return {
        "rank": rank,
        "subsection": subsection,
        "variant": variant,
    }


def extract_variant_composition_table(pages: List[str]) -> pd.DataFrame:
    """
    Extract structured information from Variant Composition pages.

    Expected information:
    - Sub-section
    - Route
    - Rank
    - Participating rank / variants
    - Anticipated rank / variants
    """
    records: List[Dict[str, Any]] = []

    for page_number, page_text in enumerate(pages, start=1):
        if not is_variant_composition_page(page_text):
            continue

        metadata = page_metadata(page_text)

        lines = [
            normalise_spaces(line)
            for line in page_text.splitlines()
            if normalise_spaces(line)
        ]

        current_subsection = ""
        current_route = ""

        for line_index, line in enumerate(lines):
            detected_subsection = extract_subsection_reference(line)

            if detected_subsection:
                current_subsection = detected_subsection

            detected_route = extract_route_reference(line)

            if detected_route:
                current_route = detected_route

            context_start = max(0, line_index - 3)
            context_end = min(len(lines), line_index + 5)

            context = normalise_spaces(
                " ".join(lines[context_start:context_end])
            )

            context_upper = context.upper()
            visual_row = parse_variant_visual_row(line)

            if visual_row:
                if visual_row["subsection"]:
                    current_subsection = visual_row["subsection"]

                sector = metadata["sector"]
                section = metadata["section"]

                if current_subsection:
                    subsection_parts = current_subsection.split("-")

                    if len(subsection_parts) == 3:
                        sector = subsection_parts[0]
                        section = subsection_parts[1]

                records.append(
                    {
                        "pdf_page": page_number,
                        "sector": sector,
                        "section": section,
                        "direction": metadata["direction"],
                        "subsection": current_subsection,
                        "route": current_route,
                        "rank": visual_row["rank"],
                        "participating_rank": "",
                        "anticipated_rank": "",
                        "participating_variants": "",
                        "anticipated_variants": "",
                        "all_variants": visual_row["variant"],
                        "source_evidence": context[:MAX_EVIDENCE_LENGTH],
                    }
                )

                # Important: do not process this same row again
                # using the paragraph/label-based parser below.
                continue
                
            relevant_markers = [
                "RANK",
                "PARTICIPATING",
                "ANTICIPATED",
                "ASSOCIATED VARIANT",
                "VARIANT COMPOSITION",
                "VARIANTS COMPOSITION",
            ]

            if not any(marker in context_upper for marker in relevant_markers):
                continue

            rank = extract_rank_value(context)

            participating_rank = extract_rank_value(
                context,
                rank_type="PARTICIPATING",
            )

            anticipated_rank = extract_rank_value(
                context,
                rank_type="ANTICIPATED",
            )

            participating_variants = extract_variants_by_type(
                context,
                "PARTICIPATING",
            )

            anticipated_variants = extract_variants_by_type(
                context,
                "ANTICIPATED",
            )

            all_variants = extract_associated_variant(context)

            # Do not add meaningless heading-only rows.
            if not any(
                [
                    rank,
                    participating_rank,
                    anticipated_rank,
                    participating_variants,
                    anticipated_variants,
                    all_variants,
                ]
            ):
                continue

            sector = metadata["sector"]
            section = metadata["section"]

            if current_subsection:
                subsection_parts = current_subsection.split("-")

                if len(subsection_parts) == 3:
                    sector = subsection_parts[0]
                    section = subsection_parts[1]

            records.append(
                {
                    "pdf_page": page_number,
                    "sector": sector,
                    "section": section,
                    "direction": metadata["direction"],
                    "subsection": current_subsection,
                    "route": current_route,
                    "rank": rank,
                    "participating_rank": participating_rank,
                    "anticipated_rank": anticipated_rank,
                    "participating_variants": participating_variants,
                    "anticipated_variants": anticipated_variants,
                    "all_variants": all_variants,
                    "source_evidence": context[:MAX_EVIDENCE_LENGTH],
                }
            )

    if not records:
        return pd.DataFrame(columns=VARIANT_COMPOSITION_COLUMNS)

    dataframe = pd.DataFrame(records)

    dataframe = dataframe.drop_duplicates(
        subset=[
            "pdf_page",
            "subsection",
            "route",
            "rank",
            "participating_rank",
            "anticipated_rank",
            "participating_variants",
            "anticipated_variants",
            "all_variants",
        ]
    )

    dataframe = dataframe.sort_values(
        by=[
            "sector",
            "section",
            "subsection",
            "route",
            "pdf_page",
        ],
        na_position="last",
    ).reset_index(drop=True)

    return dataframe[VARIANT_COMPOSITION_COLUMNS]

def subsection_sort_key(value: Any) -> Tuple[int, int, int, str]:
    """
    Sort sub-sections naturally:

        09-01-0
        09-01-1
        09-01-2
        09-02-0
    """
    subsection = safe_text(value)

    match = re.fullmatch(
        r"(\d{1,2})-(\d{1,2})-(\d{1,2})",
        subsection,
    )

    if not match:
        return (999, 999, 999, subsection)

    return (
        int(match.group(1)),
        int(match.group(2)),
        int(match.group(3)),
        subsection,
    )


def format_log_value(value: Any, decimals: int = 3) -> str:
    """Format values safely for readable TXT audit logs."""
    if value is None:
        return ""

    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass

    if isinstance(value, float):
        return f"{value:.{decimals}f}"

    return safe_text(value)


def shorten_log_text(value: Any, max_length: int = 220) -> str:
    """
    Keep the organised log readable.

    Full source evidence remains available in:
    - Full Marker-PDF Extraction Log
    - Singularities CSV
    - Excel export
    """
    text = normalise_spaces(value)

    if len(text) <= max_length:
        return text

    return text[:max_length - 3].rstrip() + "..."


def subsection_is_in_branch_list(
    branch_list: Any,
    subsection: str,
) -> bool:
    """
    Check whether a branch list contains a particular sub-section.

    Example:
        subsection = 09-01-1
        branch list = 09-01-0-0, 09-01-1-0, 09-01-2-0
    """
    target_prefix = f"{safe_text(subsection)}-"

    return any(
        safe_text(branch).strip().startswith(target_prefix)
        for branch in safe_text(branch_list).split(",")
    )


def get_all_detected_subsections(
    singularities: pd.DataFrame,
    variant_composition: pd.DataFrame,
    transmission_calculations: pd.DataFrame,
) -> List[str]:
    """
    Build one ordered list of every detected sub-section from:
    - Singularity schedules
    - Variant composition
    - Route and anticipated branch lists
    """
    subsections: List[str] = []

    def add_subsection(value: Any) -> None:
        subsection = safe_text(value)

        if subsection and subsection not in subsections:
            subsections.append(subsection)

    if not singularities.empty and "subsection" in singularities.columns:
        for subsection in singularities["subsection"]:
            add_subsection(subsection)

    if (
        not variant_composition.empty
        and "subsection" in variant_composition.columns
    ):
        for subsection in variant_composition["subsection"]:
            add_subsection(subsection)

    if not transmission_calculations.empty:
        for branch_column in [
            "route_branches",
            "anticipated_branches",
        ]:
            if branch_column not in transmission_calculations.columns:
                continue

            for branch_list in transmission_calculations[branch_column]:
                for branch in safe_text(branch_list).split(","):
                    parts = safe_text(branch).strip().split("-")

                    if len(parts) == 4:
                        add_subsection("-".join(parts[:3]))

    return sorted(subsections, key=subsection_sort_key)


def create_organised_source_log(
    singularities: pd.DataFrame,
    variant_composition: pd.DataFrame,
    transmission_calculations: pd.DataFrame,
) -> str:
    """
    Create a readable audit log grouped by sub-section.

    The previous implementation printed one large dataframe for the complete
    project. This implementation groups all source data under headings such as:

        SUB-SECTION: 09-01-0
        SUB-SECTION: 09-01-1
        SUB-SECTION: 09-01-2

    This is intended for engineering review and source verification.
    """
    separator = "=" * 120
    minor_separator = "-" * 120

    lines = [
        separator,
        "ORGANISED SUBDIVISION / VARIANT COMPOSITION EXTRACTION LOG",
        separator,
        "",
        "VIEW FORMAT: GROUPED BY SUB-SECTION",
        "Each sub-section contains its extracted singularities, Variant "
        "Composition records and related Transmission / Anticipation routes.",
        "",
        "LOCAL ABSCISSA CALCULATION",
        "Local Abscissa = Absolute Singularity K.P. - Sub-section Start K.P.",
        "",
        "Important: OCR / Marker-PDF extraction remains subject to engineering review.",
        "Use the PDF page, row number and source evidence for verification.",
        "",
    ]

    all_subsections = get_all_detected_subsections(
        singularities=singularities,
        variant_composition=variant_composition,
        transmission_calculations=transmission_calculations,
    )

    if not all_subsections:
        lines.extend(
            [
                separator,
                "NO SUB-SECTIONS DETECTED",
                separator,
                "",
                "[No singularity, variant composition, or transmission records were extracted.]",
            ]
        )
        return "\n".join(lines)

    for subsection in all_subsections:
        lines.extend(
            [
                "",
                separator,
                f"SUB-SECTION: {subsection}",
                separator,
            ]
        )

        # ---------------------------------------------------------------------
        # 1. SINGULARITIES FOR THIS SUB-SECTION
        # ---------------------------------------------------------------------
        subsection_singularities = pd.DataFrame()

        if not singularities.empty and "subsection" in singularities.columns:
            subsection_singularities = singularities[
                singularities["subsection"].astype(str).eq(subsection)
            ].copy()

        lines.extend(
            [
                "",
                "1. SINGULARITIES",
                minor_separator,
            ]
        )

        if subsection_singularities.empty:
            lines.append("[No singularity schedule records extracted for this sub-section.]")
        else:
            subsection_singularities = subsection_singularities.sort_values(
                by=[
                    "pdf_page",
                    "absolute_abscissa_m",
                    "row_number",
                ],
                na_position="last",
            )

            for _, row in subsection_singularities.iterrows():
                lines.extend(
                    [
                        (
                            f"Page {format_log_value(row.get('pdf_page'))} | "
                            f"Row {format_log_value(row.get('row_number'))} | "
                            f"Code {format_log_value(row.get('singularity_code'))}"
                        ),
                        (
                            f"  Absolute K.P.: "
                            f"{format_log_value(row.get('absolute_abscissa_m'))} m | "
                            f"Sub-section Start: "
                            f"{format_log_value(row.get('subsection_start_abscissa_m'))} m | "
                            f"Local Abscissa: "
                            f"{format_log_value(row.get('calculated_local_abscissa_m'))} m"
                        ),
                        (
                            f"  Inter-singularity: "
                            f"{format_log_value(row.get('inter_singularity_m'))} m"
                        ),
                        (
                            f"  Event: "
                            f"{shorten_log_text(row.get('singularity_name'), 280)}"
                        ),
                    ]
                )

                associated_variant = shorten_log_text(
                    row.get("associated_variant"),
                    280,
                )

                if associated_variant:
                    lines.append(
                        f"  Associated Variant: {associated_variant}"
                    )

                calculation_log = shorten_log_text(
                    row.get("calculation_log"),
                    280,
                )

                if calculation_log:
                    lines.append(f"  Calculation: {calculation_log}")

                lines.append("")

        # ---------------------------------------------------------------------
        # 2. VARIANT COMPOSITION FOR THIS SUB-SECTION
        # ---------------------------------------------------------------------
        subsection_variants = pd.DataFrame()

        if (
            not variant_composition.empty
            and "subsection" in variant_composition.columns
        ):
            subsection_variants = variant_composition[
                variant_composition["subsection"].astype(str).eq(subsection)
            ].copy()

        lines.extend(
            [
                "",
                "2. VARIANT COMPOSITION",
                minor_separator,
            ]
        )

        if subsection_variants.empty:
            lines.append("[No Variant Composition records extracted for this sub-section.]")
        else:
            subsection_variants["_rank_sort"] = pd.to_numeric(
                subsection_variants["rank"],
                errors="coerce",
            )

            subsection_variants = subsection_variants.sort_values(
                by=["pdf_page", "_rank_sort"],
                na_position="last",
            )

            for _, row in subsection_variants.iterrows():
                lines.append(
                    (
                        f"Page {format_log_value(row.get('pdf_page'))} | "
                        f"Rank: {format_log_value(row.get('rank')) or 'Not detected'}"
                    )
                )

                route = safe_text(row.get("route"))

                if route:
                    lines.append(f"  Route: {route}")

                all_variants = shorten_log_text(
                    row.get("all_variants"),
                    350,
                )

                if all_variants:
                    lines.append(f"  Variant(s): {all_variants}")

                participating_rank = safe_text(
                    row.get("participating_rank")
                )
                participating_variants = shorten_log_text(
                    row.get("participating_variants"),
                    280,
                )

                if participating_rank or participating_variants:
                    lines.append(
                        "  Participating: "
                        f"Rank {participating_rank or 'Not detected'} | "
                        f"{participating_variants or 'Variant not detected'}"
                    )

                anticipated_rank = safe_text(row.get("anticipated_rank"))
                anticipated_variants = shorten_log_text(
                    row.get("anticipated_variants"),
                    280,
                )

                if anticipated_rank or anticipated_variants:
                    lines.append(
                        "  Anticipated: "
                        f"Rank {anticipated_rank or 'Not detected'} | "
                        f"{anticipated_variants or 'Variant not detected'}"
                    )

                lines.append("")

        # ---------------------------------------------------------------------
        # 3. ROUTE / ANTICIPATION RECORDS RELATED TO THIS SUB-SECTION
        # ---------------------------------------------------------------------
        related_routes = pd.DataFrame()

        if not transmission_calculations.empty:
            related_routes = transmission_calculations[
                transmission_calculations.apply(
                    lambda route_row: (
                        subsection_is_in_branch_list(
                            route_row.get("route_branches", ""),
                            subsection,
                        )
                        or subsection_is_in_branch_list(
                            route_row.get("anticipated_branches", ""),
                            subsection,
                        )
                    ),
                    axis=1,
                )
            ].copy()

        lines.extend(
            [
                "",
                "3. RELATED TRANSMISSION / ANTICIPATION ROUTES",
                minor_separator,
            ]
        )

        if related_routes.empty:
            lines.append("[No Appendix J transmission route references this sub-section.]")
        else:
            related_routes = related_routes.sort_values(
                by=[
                    "pdf_page",
                    "route_number",
                ],
                na_position="last",
            )

            for _, row in related_routes.iterrows():
                lines.extend(
                    [
                        (
                            f"Page {format_log_value(row.get('pdf_page'))} | "
                            f"Sector {format_log_value(row.get('sector'))} | "
                            f"Section {format_log_value(row.get('section'))} | "
                            f"Route {format_log_value(row.get('route_number'))} - "
                            f"{format_log_value(row.get('route_name'))} | "
                            f"Direction: {format_log_value(row.get('direction'))}"
                        ),
                        (
                            f"  Route Branches: "
                            f"{shorten_log_text(row.get('route_branches'), 500)}"
                        ),
                        (
                            f"  Anticipated Branches: "
                            f"{shorten_log_text(row.get('anticipated_branches'), 500)}"
                        ),
                        (
                            f"  Entry Speed: "
                            f"{format_log_value(row.get('entry_speed_kph'))} kph | "
                            f"Initialisation Distance: "
                            f"{format_log_value(row.get('initialisation_distance_m'))} m | "
                            f"Transmission Time: "
                            f"{format_log_value(row.get('transmission_time_s'))} s"
                        ),
                        (
                            f"  Current Computed Distance - Invariant: "
                            f"{format_log_value(row.get('current_computed_invariant_m'))} m | "
                            f"Variant: "
                            f"{format_log_value(row.get('current_computed_variant_m'))} m"
                        ),
                        "",
                    ]
                )

    # -------------------------------------------------------------------------
    # Records which could not be assigned to a sub-section.
    # -------------------------------------------------------------------------
    unassigned_singularities = pd.DataFrame()

    if not singularities.empty and "subsection" in singularities.columns:
        unassigned_singularities = singularities[
            singularities["subsection"].fillna("").astype(str).str.strip().eq("")
        ].copy()

    if not unassigned_singularities.empty:
        lines.extend(
            [
                "",
                separator,
                "UNASSIGNED SINGULARITY RECORDS",
                separator,
                "",
                "These records did not contain a reliable explicit Sub Section reference.",
                "They require engineering review against the original PDF.",
                "",
            ]
        )

        for _, row in unassigned_singularities.iterrows():
            lines.append(
                (
                    f"Page {format_log_value(row.get('pdf_page'))} | "
                    f"Row {format_log_value(row.get('row_number'))} | "
                    f"K.P. {format_log_value(row.get('absolute_abscissa_m'))} m | "
                    f"{shorten_log_text(row.get('singularity_name'), 300)}"
                )
            )

    lines.extend(
        [
            "",
            separator,
            "END OF ORGANISED SUB-SECTION LOG",
            separator,
        ]
    )

    return "\n".join(lines)

def extract_transmission_calculation_table(
    pages: List[str],
) -> pd.DataFrame:
    """
    Extract information from transmission-time and anticipation-distance
    calculation pages.

    Typical Appendix J page text:

        1 - First route, to Up TCL :
        09-01-0-0, 09-01-1-0, ...

        - Anticipated branches to be run :
        09-03-0-0, 09-03-0-2, ...

        Entry speed : Ve = 135 km/h
        Initialisation distance at 22 km/h = 160 m
    """
    records: List[Dict[str, Any]] = []

    for page_number, page_text in enumerate(pages, start=1):
        if not is_transmission_calculation_page(page_text):
            continue

        text = normalise_spaces(page_text)
        metadata = page_metadata(text)

        sector = metadata["sector"]
        section = metadata["section"]

        sector_section_match = re.search(
            r"\bSECTOR\s*(\d{1,2})\s*,?\s*SECTION\s*(\d{1,2})",
            text,
            flags=re.IGNORECASE,
        )

        if sector_section_match:
            sector = f"{int(sector_section_match.group(1)):02d}"
            section = f"{int(sector_section_match.group(2)):02d}"

        route_blocks = re.split(
            r"(?=\b\d+\s*-\s*"
            r"(?:FIRST|SECOND|THIRD)\s+ROUTE\b)",
            text,
            flags=re.IGNORECASE,
        )

        for route_block in route_blocks:
            route_match = re.search(
                r"\b(?P<route_number>\d+)\s*-\s*"
                r"(?P<route_name>FIRST|SECOND|THIRD)\s+ROUTE"
                r"(?:\s*,?\s*TO\s*(?P<direction>UP|DN|DOWN)\s+TCL)?"
                r"\s*[:=]?\s*"
                r"(?P<route_branches>.*?)"
                r"(?="
                r"\s*-\s*ANTICIPATED\s+BRANCHES|"
                r"\s*ENTRY\s+SPEED|"
                r"$"
                r")",
                route_block,
                flags=re.IGNORECASE,
            )

            if not route_match:
                continue

            raw_direction = safe_text(
                route_match.group("direction")
            ).upper()

            if raw_direction == "UP":
                direction = "Up"
            elif raw_direction in {"DN", "DOWN"}:
                direction = "Down"
            else:
                direction = ""

            route_branches = ", ".join(
                extract_branch_references(
                    route_match.group("route_branches")
                )
            )

            anticipated_match = re.search(
                r"ANTICIPATED\s+BRANCHES\s+TO\s+BE\s+RUN"
                r"\s*[:=]?\s*"
                r"(?P<anticipated_branches>.*?)"
                r"(?="
                r"\s*ENTRY\s+SPEED|"
                r"\s*\d+\s*-\s*"
                r"(?:FIRST|SECOND|THIRD)\s+ROUTE|"
                r"$"
                r")",
                route_block,
                flags=re.IGNORECASE,
            )

            anticipated_branches = ""

            if anticipated_match:
                anticipated_branches = ", ".join(
                    extract_branch_references(
                        anticipated_match.group(
                            "anticipated_branches"
                        )
                    )
                )

            entry_speed_kph = extract_number_after_label(
                route_block,
                r"ENTRY\s+SPEED.*?V\s*[Ee]\s*=",
            )

            initialisation_distance_m = extract_number_after_label(
                route_block,
                r"INITIALI[ZS]ATION\s+DISTANCE.*?22\s*KM\s*/?\s*H\s*=",
            )

            running_time_s = extract_number_after_label(
                route_block,
                r"\bRUNNING\s+TIME",
            )

            dwell_time_s = extract_number_after_label(
                route_block,
                r"\bDWELL\s+TIME",
            )

            loop_count = extract_number_after_label(
                route_block,
                r"LOOPS?\s+(?:NBER|NUMBER|NO\.?)\s*:\s*L[NH]",
            )

            message_elements = extract_number_after_label(
                route_block,
                r"ELTS?\s+(?:NBER|NUMBER|NO\.?)\s*:\s*N",
            )

            transmission_time_s = extract_number_after_label(
                route_block,
                r"\bTR[I1]\b",
            )

            visibility_invariant, visibility_variant = (
                extract_two_numbers_after_label(
                    route_block,
                    r"MINIMUM\s+VISIBILITY\s+DISTANCE",
                )
            )

            braking_invariant, braking_variant = (
                extract_two_numbers_after_label(
                    route_block,
                    r"SECTION\s+BRAKING\s+DISTANCE",
                )
            )

            downstream_invariant, downstream_variant = (
                extract_two_numbers_after_label(
                    route_block,
                    r"DOWNSTREAM\s+REQUEST",
                )
            )

            computed_invariant, computed_variant = (
                extract_two_numbers_after_label(
                    route_block,
                    r"CURRENT\s+COMPUTED",
                )
            )

            # Total running time. Restrict to the first Total before
            # "Anticipation distance for section".
            total_running_time_match = re.search(
                r"\bTOTAL\s+(-?\d+(?:[,.]\d+)?)\s*S",
                route_block,
                flags=re.IGNORECASE,
            )

            total_running_time_s = None

            if total_running_time_match:
                total_running_time_s = to_float(
                    total_running_time_match.group(1)
                )

            # Anticipation total appears after braking distance.
            total_anticipation_match = re.search(
                r"SECTION\s+BRAKING\s+DISTANCE.*?"
                r"\bTOTAL\s+"
                r"(-?\d+(?:[,.]\d+)?)\s*M?\s+"
                r"(-?\d+(?:[,.]\d+)?)\s*M?",
                route_block,
                flags=re.IGNORECASE,
            )

            total_anticipation_invariant_m = None
            total_anticipation_variant_m = None

            if total_anticipation_match:
                total_anticipation_invariant_m = to_float(
                    total_anticipation_match.group(1)
                )

                total_anticipation_variant_m = to_float(
                    total_anticipation_match.group(2)
                )

            comments_match = re.search(
                r"COMMENTS?\s*:\s*(.+?)"
                r"(?="
                r"\s*\d+\s*-\s*"
                r"(?:FIRST|SECOND|THIRD)\s+ROUTE|"
                r"$"
                r")",
                route_block,
                flags=re.IGNORECASE,
            )

            comments = ""

            if comments_match:
                comments = normalise_spaces(
                    comments_match.group(1)
                )

            records.append(
                {
                    "pdf_page": page_number,
                    "sector": sector,
                    "section": section,
                    "route_number": safe_text(
                        route_match.group("route_number")
                    ),
                    "route_name": safe_text(
                        route_match.group("route_name")
                    ).title(),
                    "direction": direction,
                    "route_branches": route_branches,
                    "anticipated_branches": anticipated_branches,
                    "entry_speed_kph": entry_speed_kph,
                    "initialisation_distance_m": (
                        initialisation_distance_m
                    ),
                    "running_time_s": running_time_s,
                    "dwell_time_s": dwell_time_s,
                    "total_running_time_s": total_running_time_s,
                    "loop_count": loop_count,
                    "message_elements": message_elements,
                    "transmission_time_s": transmission_time_s,
                    "minimum_visibility_invariant_m": (
                        visibility_invariant
                    ),
                    "minimum_visibility_variant_m": (
                        visibility_variant
                    ),
                    "braking_distance_invariant_m": braking_invariant,
                    "braking_distance_variant_m": braking_variant,
                    "total_anticipation_invariant_m": (
                        total_anticipation_invariant_m
                    ),
                    "total_anticipation_variant_m": (
                        total_anticipation_variant_m
                    ),
                    "downstream_request_invariant_m": (
                        downstream_invariant
                    ),
                    "downstream_request_variant_m": (
                        downstream_variant
                    ),
                    "current_computed_invariant_m": (
                        computed_invariant
                    ),
                    "current_computed_variant_m": (
                        computed_variant
                    ),
                    "comments": comments,
                    "source_evidence": route_block[:MAX_EVIDENCE_LENGTH],
                }
            )

    if not records:
        return pd.DataFrame(
            columns=TRANSMISSION_CALCULATION_COLUMNS
        )

    dataframe = pd.DataFrame(records)

    dataframe = dataframe.drop_duplicates(
        subset=[
            "pdf_page",
            "route_number",
            "route_name",
            "route_branches",
        ]
    )

    dataframe = dataframe.sort_values(
        by=[
            "sector",
            "section",
            "pdf_page",
            "route_number",
        ],
        na_position="last",
    ).reset_index(drop=True)

    return dataframe[TRANSMISSION_CALCULATION_COLUMNS]


def is_invariant_mapping_page(page_text: str) -> bool:
    """
    Identify invariant emission / reception pages containing a mapping such as:

        580 2440 09-01-0 8 7
        581 2450 09-01-1 8
        582 2460 09-01-2 8
    """
    compact = compact_ocr_text(page_text)

    return (
        "INVARIANTS" in compact
        and (
            "SUBSECTION" in compact
            or "SUBDIVISION" in compact
        )
        and (
            "HEXADEC" in compact
            or "DECIMAL" in compact
        )
    )


def normalise_hexadecimal(value: Any) -> str:
    """
    Return a clean uppercase hexadecimal identifier.

    Examples:
        2440 -> 2440
        24C0 -> 24C0
        39D3 -> 39D3
        25C0 -> 25C0
    """
    text = safe_text(value).upper()
    text = re.sub(r"[^0-9A-F]", "", text)

    if not text:
        return ""

    if not re.fullmatch(r"[0-9A-F]{3,6}", text):
        return ""

    return text


def extract_invariant_mapping_table(
    pages: List[str],
) -> pd.DataFrame:
    """
    Extract sub-section / decimal / hexadecimal mapping from invariant pages.

    Example source format:
        580 2440 09-01-0 8 7
        581 2450 09-01-1 8
        582 2460 09-01-2 8

    This mapping is used to populate:
    - participating_branch
    - participating_variant_number
    - participating_variant_hex
    - anticipated_branch
    - anticipated_variant_number
    - anticipated_variant_hex

    It does not assume any fixed station or sector.
    """
    records: List[Dict[str, Any]] = []

    for page_number, page_text in enumerate(pages, start=1):
        if not is_invariant_mapping_page(page_text):
            continue

        page_upper = page_text.upper()

        loop_match = re.search(
            r"\bLOOP\s+([A-Z0-9]+)",
            page_upper,
            flags=re.IGNORECASE,
        )

        loop_reference = (
            safe_text(loop_match.group(1))
            if loop_match
            else ""
        )

        direction = ""

        if re.search(r"\bNORMAL\s+UP\b", page_upper):
            direction = "Up"
        elif re.search(r"\bNORMAL\s+DOWN\b", page_upper):
            direction = "Down"
        elif re.search(r"\bBIDIRECTIONAL\s+CONDITION\s*:\s*UP\b", page_upper):
            direction = "Up"
        elif re.search(r"\bBIDIRECTIONAL\s+CONDITION\s*:\s*(?:DN|DOWN)\b", page_upper):
            direction = "Down"

        lines = [
            normalise_spaces(line)
            for line in page_text.splitlines()
            if normalise_spaces(line)
        ]

        for line in lines:
            subsection_match = re.search(
                r"\b(?P<sector>\d{1,2})\s*[-–]\s*"
                r"(?P<section>\d{1,2})\s*[-–]\s*"
                r"(?P<subsection>\d{1,2})\b",
                line,
            )

            if not subsection_match:
                continue

            subsection = normalise_subsection_parts(
                subsection_match.group("sector"),
                subsection_match.group("section"),
                subsection_match.group("subsection"),
            )

            before_subsection = line[:subsection_match.start()]

            # Typical source pattern:
            # 580 2440 09-01-0 8 7
            before_tokens = re.findall(
                r"\b[0-9A-F]{3,6}\b",
                before_subsection.upper(),
            )

            if len(before_tokens) < 2:
                continue

            decimal_candidate = before_tokens[-2]
            hex_candidate = before_tokens[-1]

            # Decimal must contain only digits.
            if not decimal_candidate.isdigit():
                continue

            hexadecimal = normalise_hexadecimal(hex_candidate)

            if not hexadecimal:
                continue

            after_subsection = line[subsection_match.end():]

            after_numbers = re.findall(
                r"\b\d+(?:[.,]\d+)?\b",
                after_subsection,
            )

            element_count = ""
            tsr_nr_count = ""
            branch_length_m: Optional[float] = None

            if after_numbers:
                element_count = after_numbers[0]

            if len(after_numbers) >= 2:
                tsr_nr_count = after_numbers[1]

            distance_match = re.search(
                r"(-?\d[\d,]*(?:\.\d+)?)\s*m\b",
                after_subsection,
                flags=re.IGNORECASE,
            )

            if distance_match:
                branch_length_m = to_float(distance_match.group(1))

            records.append(
                {
                    "pdf_page": page_number,
                    "loop_reference": loop_reference,
                    "direction": direction,
                    "sector": subsection.split("-")[0],
                    "section": subsection.split("-")[1],
                    "subsection": subsection,
                    "variant_number_decimal": decimal_candidate,
                    "variant_number_hex": hexadecimal,
                    "element_count": element_count,
                    "tsr_nr_count": tsr_nr_count,
                    "branch_length_m": branch_length_m,
                    "source_evidence": line[:MAX_EVIDENCE_LENGTH],
                }
            )

    if not records:
        return pd.DataFrame(columns=INVARIANT_MAPPING_COLUMNS)

    dataframe = pd.DataFrame(records)

    dataframe = dataframe.drop_duplicates(
        subset=[
            "subsection",
            "variant_number_decimal",
            "variant_number_hex",
            "loop_reference",
            "direction",
        ]
    )

    dataframe = dataframe.sort_values(
        by=[
            "sector",
            "section",
            "subsection",
            "pdf_page",
        ],
        na_position="last",
    ).reset_index(drop=True)

    return dataframe[INVARIANT_MAPPING_COLUMNS]


# =============================================================================
# REGISTER ENRICHMENT FROM TRANSMISSION / ANTICIPATION TABLES
# =============================================================================

def join_unique_values(values: pd.Series) -> str:
    cleaned = [
        safe_text(value)
        for value in values
        if safe_text(value)
    ]

    return ", ".join(dict.fromkeys(cleaned))


def branch_matches_subsection(
    branch_list: str,
    subsection: str,
) -> bool:
    """
    Example:
        subsection: 09-01-2
        branch:     09-01-2-0
    """
    subsection = safe_text(subsection)

    if not subsection:
        return False

    prefix = f"{subsection}-"

    return any(
        safe_text(branch).strip().startswith(prefix)
        for branch in safe_text(branch_list).split(",")
    )


def branches_to_subsections(branch_list: str) -> str:
    """
    Convert a comma-separated branch list such as:

        09-01-0-0, 09-01-1-0, 09-03-0-2

    into:

        09-01-0, 09-01-1, 09-03-0
    """
    subsections: List[str] = []

    for branch in safe_text(branch_list).split(","):
        parts = safe_text(branch).strip().split("-")

        if len(parts) != 4:
            continue

        subsection = "-".join(parts[:3])

        if subsection not in subsections:
            subsections.append(subsection)

    return ", ".join(subsections)


def enrich_register_with_transmission_data(
    register: pd.DataFrame,
    transmission_calculations: pd.DataFrame,
) -> pd.DataFrame:
    """
    Populate participating and anticipated branches/sub-sections by matching
    a register row's sub-section to Appendix J route calculations.

    This is a planning aid only. The output requires engineering review.
    """
    output = register.copy()

    if output.empty or transmission_calculations.empty:
        return output

    for index, register_row in output.iterrows():
        subsection = safe_text(register_row.get("subsection"))

        if not subsection:
            continue

        matching_rows = transmission_calculations[
            transmission_calculations.apply(
                lambda route_row: (
                    branch_matches_subsection(
                        route_row.get("route_branches", ""),
                        subsection,
                    )
                    or branch_matches_subsection(
                        route_row.get("anticipated_branches", ""),
                        subsection,
                    )
                ),
                axis=1,
            )
        ]

        if matching_rows.empty:
            continue

        participating_branches = join_unique_values(
            matching_rows["route_branches"]
        )

        anticipated_branches = join_unique_values(
            matching_rows["anticipated_branches"]
        )

        output.at[index, "participating_branches"] = (
            participating_branches
        )

        output.at[index, "anticipated_branches"] = (
            anticipated_branches
        )

        output.at[index, "participating_subsections"] = (
            branches_to_subsections(participating_branches)
        )

        output.at[index, "anticipated_subsections"] = (
            branches_to_subsections(anticipated_branches)
        )

    return output

def first_non_empty(values: pd.Series) -> str:
    for value in values:
        text = safe_text(value)

        if text:
            return text

    return ""


def first_branch_for_subsection(
    branch_list: str,
    subsection: str,
) -> str:
    prefix = f"{safe_text(subsection)}-"

    for branch in safe_text(branch_list).split(","):
        branch = safe_text(branch)

        if branch.startswith(prefix):
            return branch

    return ""

def find_first_singularity_in_subsections(
    singularities: pd.DataFrame,
    subsections: List[str],
) -> Optional[pd.Series]:
    """
    Find the first extracted singularity in one of the anticipated
    sub-sections. This is a conservative fallback only.

    The resulting record is marked for engineering review because the exact
    anticipated variant may require route-specific Variant Composition logic.
    """
    if singularities.empty or not subsections:
        return None

    candidates = singularities[
        singularities["subsection"].isin(subsections)
    ].copy()

    if candidates.empty:
        return None

    candidates = candidates.sort_values(
        by=[
            "pdf_page",
            "absolute_abscissa_m",
            "row_number",
        ],
        na_position="last",
    )

    return candidates.iloc[0]


def ensure_register_numeric_columns(
    register: pd.DataFrame,
) -> pd.DataFrame:
    """
    Force numeric engineering columns to standard NumPy float64 columns.

    This intentionally removes and reinserts each column rather than relying
    on Pandas to cast an existing Arrow-backed string column in place.

    Streamlit/Pandas may otherwise preserve an Arrow string dtype and reject
    later assignments such as 0.0 with:

        Invalid value '0.0' for dtype 'str'
    """
    output = register.copy()

    numeric_columns = [
        "abscissa_m",
        "absolute_abscissa_m",
        "subsection_start_abscissa_m",
        "inter_singularity_m",
        "participating_abscissa_m",
        "anticipated_abscissa_m",
        "tsr_value_kph",
    ]

    for column in numeric_columns:
        # Preserve the existing column position in the register.
        if column in output.columns:
            position = output.columns.get_loc(column)
            existing_values = output[column].tolist()
        else:
            position = len(output.columns)
            existing_values = [None] * len(output)

        # Convert every existing value explicitly to float or NaN.
        numeric_values: List[float] = []

        for value in existing_values:
            numeric_value = to_float(value)

            if numeric_value is None:
                numeric_values.append(float("nan"))
            else:
                numeric_values.append(float(numeric_value))

        # Create a normal float64 Series, not a Pandas Arrow / String series.
        numeric_series = pd.Series(
            numeric_values,
            index=output.index,
            name=column,
            dtype="float64",
        )

        # Critical: remove the old Arrow string column completely.
        if column in output.columns:
            output = output.drop(columns=[column])

        # Reinsert a genuine float64 column at its original position.
        output.insert(
            loc=position,
            column=column,
            value=numeric_series,
        )
        
    for column in numeric_columns:
        if not pd.api.types.is_numeric_dtype(output[column]):
            raise TypeError(
                f"Register column '{column}' could not be converted "
                f"to a numeric dtype. Actual dtype: {output[column].dtype}"
            )

    return output

def set_register_float_value(
    dataframe: pd.DataFrame,
    index: Any,
    column: str,
    value: Optional[float],
) -> pd.DataFrame:
    """
    Safely set one numeric register value without assigning a float directly
    into a potentially Arrow-string-backed DataFrame column.

    The complete column is rebuilt as ordinary NumPy float64 before it is
    inserted back into the DataFrame.
    """
    output = dataframe.copy()

    # Preserve the original column position where possible.
    if column in output.columns:
        position = output.columns.get_loc(column)
        source_values = output[column].tolist()
    else:
        position = len(output.columns)
        source_values = [None] * len(output)

    # Build a standalone ordinary float64 Series.
    numeric_values: List[float] = []

    for source_value in source_values:
        numeric_value = to_float(source_value)

        numeric_values.append(
            float(numeric_value)
            if numeric_value is not None
            else float("nan")
        )

    numeric_series = pd.Series(
        numeric_values,
        index=output.index,
        dtype="float64",
        name=column,
    )

    # Update the standalone Series, NOT the DataFrame Arrow column.
    numeric_series.loc[index] = (
        float(value)
        if value is not None
        else float("nan")
    )

    # Completely remove any existing Arrow/string column.
    if column in output.columns:
        output = output.drop(columns=[column])

    # Insert a known float64 replacement in the original position.
    output.insert(
        loc=position,
        column=column,
        value=numeric_series,
    )

    return output


def enrich_register_execution_plan(
    register: pd.DataFrame,
    singularities: pd.DataFrame,
    variant_composition: pd.DataFrame,
    transmission_calculations: pd.DataFrame,
    invariant_mapping: pd.DataFrame,
) -> pd.DataFrame:
    """
    Populate automatic draft Participate / Anticipate planning fields.

    Participate information comes directly from the singularity event.

    Anticipate information comes from Appendix J route branch records.
    If several anticipated routes exist, all candidates are retained and
    the record remains subject to engineering review.
    """
    output = ensure_register_numeric_columns(register)

    if output.empty:
        return output

    for index, row in output.iterrows():
        subsection = safe_text(row.get("subsection"))
        associated_variant = safe_text(row.get("associated_variant"))

        if not subsection:
            continue

        # -------------------------------------------------------------
        # PARTICIPATE: directly supported by source singularity schedule.
        # -------------------------------------------------------------
        output.at[index, "participating_subsections"] = subsection

        participating_mapping = find_invariant_mapping(
            invariant_mapping=invariant_mapping,
            subsection=subsection,
        )

        if participating_mapping is not None:
            output.at[index, "participating_variant_number"] = safe_text(
                participating_mapping.get("variant_number_decimal")
            )

            output.at[index, "participating_variant_hex"] = safe_text(
                participating_mapping.get("variant_number_hex")
            )

            # Branch field should use hexadecimal branch/loop reference if that is
            # the approved convention used by the project test-sheet format.
            output.at[index, "participating_branch"] = safe_text(
                participating_mapping.get("variant_number_hex")
            )

        output.at[index, "participating_variant"] = associated_variant
        participating_abscissa = to_float(row.get("abscissa_m"))

        output = set_register_float_value(
            dataframe=output,
            index=index,
            column="participating_abscissa_m",
            value=participating_abscissa,
        )

        output.at[index, "planning_source"] = (
            "Singularity Schedule + Variant Composition + "
            "Transmission/Anticipation Calculation"
        )

        output.at[index, "planning_review_status"] = (
            "Engineering review required"
        )

        # Look up the participating rank / variant in Variant Composition.
        variant_rows = variant_composition[
            variant_composition["subsection"].eq(subsection)
        ]

        if not variant_rows.empty:
            matching_variant_rows = variant_rows[
                variant_rows["all_variants"]
                .astype(str)
                .str.contains(
                    re.escape(associated_variant),
                    case=False,
                    na=False,
                )
            ]

            if matching_variant_rows.empty:
                matching_variant_rows = variant_rows

            output.at[index, "participating_variant_rank"] = (
                first_non_empty(matching_variant_rows["rank"])
            )

        # -------------------------------------------------------------
        # Find transmission route rows containing this source subsection.
        # -------------------------------------------------------------
        matching_routes = transmission_calculations[
            transmission_calculations["route_branches"].apply(
                lambda value: branch_matches_subsection(
                    value,
                    subsection,
                )
            )
        ].copy()

        if matching_routes.empty:
            output.at[index, "planning_confidence"] = (
                "No Appendix J route record matched source sub-section"
            )
            continue

        participating_branches: List[str] = []
        anticipated_branches: List[str] = []
        anticipated_subsections: List[str] = []

        for _, route_row in matching_routes.iterrows():
            participating_branch = first_branch_for_subsection(
                route_row.get("route_branches", ""),
                subsection,
            )

            if participating_branch:
                participating_branches.append(participating_branch)

            for anticipated_branch in safe_text(
                route_row.get("anticipated_branches", "")
            ).split(","):
                anticipated_branch = safe_text(anticipated_branch)

                if not anticipated_branch:
                    continue

                anticipated_branches.append(anticipated_branch)

                parts = anticipated_branch.split("-")

                if len(parts) == 4:
                    anticipated_subsections.append(
                        "-".join(parts[:3])
                    )

        participating_branches = list(
            dict.fromkeys(participating_branches)
        )

        anticipated_branches = list(
            dict.fromkeys(anticipated_branches)
        )

        anticipated_subsections = list(
            dict.fromkeys(anticipated_subsections)
        )

        output.at[index, "participating_branches"] = ", ".join(
            participating_branches
        )

        # Use the primary participating branch in the main test-sheet location header.
        if participating_branches:
            output.at[index, "branch"] = participating_branches[0]

        output.at[index, "anticipated_branches"] = ", ".join(
            anticipated_branches
        )

        output.at[index, "anticipated_subsections"] = ", ".join(
            anticipated_subsections
        )
        # Find an anticipated singularity candidate from the extracted
        # Singularities schedule. This provides an automatically pre-filled
        # local abscissa candidate for the test sheet.
        anticipated_singularity = find_first_singularity_in_subsections(
            singularities=singularities,
            subsections=anticipated_subsections,
        )

        if anticipated_singularity is not None:
            anticipated_abscissa = to_float(
                anticipated_singularity.get(
                    "calculated_local_abscissa_m"
                )
            )

            output = set_register_float_value(
                dataframe=output,
                index=index,
                column="anticipated_abscissa_m",
                value=anticipated_abscissa,
            )
            
        # -------------------------------------------------------------
        # ANTICIPATE: retain the first route candidate for the main
        # test-sheet cells, but retain ALL route candidates in the plural
        # anticipated_branch(es) / anticipated_sub-section(s) fields.
        # -------------------------------------------------------------
        if anticipated_subsections:
            primary_anticipated_subsection = anticipated_subsections[0]

            output.at[index, "anticipated_branch"] = (
                first_branch_for_subsection(
                    ", ".join(anticipated_branches),
                    primary_anticipated_subsection,
                )
            )

            anticipated_mapping = find_invariant_mapping(
                invariant_mapping=invariant_mapping,
                subsection=primary_anticipated_subsection,
            )

            if anticipated_mapping is not None:
                output.at[index, "anticipated_variant_number"] = safe_text(
                    anticipated_mapping.get(
                        "variant_number_decimal"
                    )
                )

                output.at[index, "anticipated_variant_hex"] = safe_text(
                    anticipated_mapping.get(
                        "variant_number_hex"
                    )
                )

            anticipated_variant_rows = variant_composition[
                variant_composition["subsection"].eq(
                    primary_anticipated_subsection
                )
            ].copy()

            if not anticipated_variant_rows.empty:
                output.at[index, "anticipated_variant"] = (
                    first_non_empty(
                        anticipated_variant_rows["all_variants"]
                    )
                )

                output.at[index, "anticipated_variant_rank"] = (
                    first_non_empty(
                        anticipated_variant_rows["rank"]
                    )
                )

            if len(anticipated_subsections) == 1:
                output.at[index, "planning_confidence"] = (
                    "Single anticipated sub-section automatically identified"
                )
            else:
                output.at[index, "planning_confidence"] = (
                    "Multiple anticipated routes found. The first route "
                    "candidate was pre-filled; review before approval."
                )

        else:
            output.at[index, "planning_confidence"] = (
                "No anticipated branch could be extracted"
            )

    return ensure_register_numeric_columns(output)

# =============================================================================
# MAIN REGISTER EXTRACTION
# =============================================================================

def extract_test_register_from_pdf(
    pages: List[str],
    progress_bar: Any,
    progress_text: Any,
) -> pd.DataFrame:
    records: List[Dict[str, Any]] = []
    total_pages = len(pages)

    for page_number, page_text in enumerate(pages, start=1):
        progress_text.info(
            f"Reading and analysing page {page_number} of {total_pages}..."
        )

        progress_bar.progress(int(page_number / total_pages * 100))

        if not is_singularity_schedule_page(page_text):
            continue

        metadata = page_metadata(page_text)

        lines = [
            normalise_spaces(line)
            for line in page_text.splitlines()
            if normalise_spaces(line)
        ]

        current_subsection = ""
        current_subsection_start_abscissa: Optional[float] = None

        for line_index, line in enumerate(lines):
            parsed_row = parse_singularity_row(line)

            context_start = max(0, line_index - 3)
            context_end = min(len(lines), line_index + 5)

            context = normalise_spaces(
                " ".join(lines[context_start:context_end])
            )

            # A subsection start is valid only where the actual singularity row
            # explicitly contains 'Sub Section'. Do not use nearby OCR context for this,
            # otherwise ranks, K.P.s and unrelated values can become false subsections.
            detected_subsection = extract_explicit_subsection_reference(line)

            if detected_subsection and parsed_row is not None:
                current_subsection = detected_subsection
                current_subsection_start_abscissa = parsed_row["abscissa_m"]

            if parsed_row is None:
                continue

            matched_tests = identify_tests(context)

            if not matched_tests:
                continue

            sector = metadata["sector"]
            section = metadata["section"]

            if current_subsection:
                subsection_parts = current_subsection.split("-")

                if len(subsection_parts) == 3:
                    sector = subsection_parts[0]
                    section = subsection_parts[1]

            local_abscissa, calculation_log = calculate_local_abscissa(
                absolute_abscissa_m=parsed_row["abscissa_m"],
                subsection_start_abscissa_m=current_subsection_start_abscissa,
                subsection=current_subsection,
            )

            for test_code in matched_tests:
                test_rule = TEST_RULES[test_code]

                records.append(
                    {
                        "test_code": test_code,
                        "test_id": test_rule["id"],
                        "test_name": test_rule["name"],
                        "sector": sector,
                        "section": section,
                        "subsection": current_subsection,
                        "branch": "",
                        "direction": metadata["direction"],

                        # Test-sheet-local calculated abscissa.
                        "abscissa_m": local_abscissa,

                        # Original schedule/source absolute chainage.
                        "absolute_abscissa_m": parsed_row["abscissa_m"],

                        # Chainage of the active section start.
                        "subsection_start_abscissa_m": (
                            current_subsection_start_abscissa
                        ),

                        "inter_singularity_m": parsed_row[
                            "inter_singularity_m"
                        ],
                        "row_number": parsed_row["row_number"],
                        "singularity_code": parsed_row[
                            "singularity_code"
                        ],
                        "event_name": infer_event_name(context),
                        "associated_variant": extract_associated_variant(
                            context
                        ),
                        "location_name": extract_location_name(context),
                        "source_page": page_number,
                        "source_evidence": context[:MAX_EVIDENCE_LENGTH],
                        "calculation_log": calculation_log,
                        "review_status": "To be reviewed",
                        "remarks": (
                            "Generated from Subdivision PDF/OCR. "
                            "Engineering verification is mandatory before use."
                        ),
                        "trackside_version": "",
                        "atp_version": "",
                        "ato_version": "",

                        "test_identification_source": (
                            "Generic singularity / keyword inference"
                        ),
                        "selected_for_generation": False,

                        "data_completeness_status": "Not assessed",
                        "missing_source_documents": "",
                        "generation_eligibility": "Draft only",

                        "participating_variant": "",
                        "anticipated_variant": "",
                        "participating_subsections": "",
                        "anticipated_subsections": "",
                        "participating_branches": "",
                        "anticipated_branches": "",

                        "track_circuit": extract_track_circuit_reference(context),
                        "signal_reference": "",
                        "point_reference": "",
                        "station_number": extract_station_number(context),
                        "platform": "",
                        "return_channel_number": extract_return_channel_number(context),
                        "change_of_end_reference": extract_change_of_end_reference(context),
                        "shunt_route_name": "",
                        "tsr_value_kph": None,
                        
                        "participating_variant_rank": "",
                        "participating_variant_number": "",
                        "participating_variant_hex": "",
                        "participating_abscissa_m": None,
                        "participating_branch": "",

                        "anticipated_variant_rank": "",
                        "anticipated_variant_number": "",
                        "anticipated_variant_hex": "",
                        "anticipated_abscissa_m": None,
                        "anticipated_branch": "",

                        "planning_source": (
                            "Marker-PDF extraction – requires approved route-plan review"
                        ),
                        "planning_confidence": "Not assessed",
                        "planning_review_status": "Engineering review required",
                    }
                )

    progress_bar.progress(100)

    if not records:
        return pd.DataFrame(columns=REGISTER_COLUMNS)

    dataframe = pd.DataFrame(records)

    dataframe = dataframe.drop_duplicates(
        subset=[
            "test_code",
            "source_page",
            "row_number",
            "absolute_abscissa_m",
            "subsection",
        ]
    )

    dataframe = dataframe.sort_values(
        by=[
            "sector",
            "section",
            "subsection",
            "absolute_abscissa_m",
            "test_code",
        ],
        na_position="last",
    ).reset_index(drop=True)

    return dataframe[REGISTER_COLUMNS]


def apply_test_details(register: pd.DataFrame) -> pd.DataFrame:
    output = register.copy()

    for index in output.index:
        test_code = safe_text(output.at[index, "test_code"])

        if test_code in TEST_RULES:
            output.at[index, "test_id"] = TEST_RULES[test_code]["id"]
            output.at[index, "test_name"] = TEST_RULES[test_code]["name"]
        else:
            output.at[index, "test_id"] = ""
            output.at[index, "test_name"] = ""

    return output

# =============================================================================
# REGISTER TXT EXPORT
# =============================================================================

def create_register_text(
    register: pd.DataFrame,
    project_info: Dict[str, str],
) -> str:
    lines = [
        "=" * 110,
        "ATC LOW-SPEED DYNAMIC TEST REGISTER",
        "=" * 110,
        f"Project / Contract: {project_info.get('project', '')}",
        f"Procedure Reference: {project_info.get('procedure_reference', '')}",
        f"Procedure Title: {project_info.get('procedure_title', '')}",
        f"Generated Date: {date.today()}",
        f"Number of Records: {len(register)}",
        "",
    ]

    for sequence, (_, row) in enumerate(register.iterrows(), start=1):
        lines.extend(
            [
                "=" * 110,
                f"RECORD {sequence}",
                "=" * 110,
                f"Test: {safe_text(row.get('test_name'))}",
                f"Test Code: {safe_text(row.get('test_code'))}",
                f"Test ID: {safe_text(row.get('test_id'))}",
                f"Review Status: {safe_text(row.get('review_status'))}",
                "",
                "LOCATION",
                f"Sector: {safe_text(row.get('sector'))}",
                f"Section: {safe_text(row.get('section'))}",
                f"Sub-section: {safe_text(row.get('subsection'))}",
                f"Branch: {safe_text(row.get('branch'))}",
                f"Direction: {safe_text(row.get('direction'))}",
                f"Event: {safe_text(row.get('event_name'))}",
                f"Location / Asset: {safe_text(row.get('location_name'))}",
                "",
                "CHAINAGE",
                f"Absolute Chainage: "
                f"{format_distance(row.get('absolute_abscissa_m'))}",
                f"Sub-section Start Chainage: "
                f"{format_distance(row.get('subsection_start_abscissa_m'))}",
                f"Calculated Local Abscissa: "
                f"{format_distance(row.get('abscissa_m'))}",
                "",
                "VARIANT / ROUTE PLANNING",
                f"Associated Variant: "
                f"{safe_text(row.get('associated_variant'))}",
                f"Participating Variant: "
                f"{safe_text(row.get('participating_variant'))}",
                f"Anticipated Variant: "
                f"{safe_text(row.get('anticipated_variant'))}",
                f"Participating Sub-section(s): "
                f"{safe_text(row.get('participating_subsections'))}",
                f"Anticipated Sub-section(s): "
                f"{safe_text(row.get('anticipated_subsections'))}",
                f"Participating Branch(es): "
                f"{safe_text(row.get('participating_branches'))}",
                f"Anticipated Branch(es): "
                f"{safe_text(row.get('anticipated_branches'))}",
                "",
                "TEST-SPECIFIC INFORMATION",
                f"Track Circuit: {safe_text(row.get('track_circuit'))}",
                f"Station Number: {safe_text(row.get('station_number'))}",
                f"Return Channel Number: "
                f"{safe_text(row.get('return_channel_number'))}",
                f"Change of End Reference: "
                f"{safe_text(row.get('change_of_end_reference'))}",
                "",
                "SOURCE TRACEABILITY",
                f"Source Page / Row: "
                f"{safe_text(row.get('source_page'))} / "
                f"{safe_text(row.get('row_number'))}",
                f"Singularity Code: "
                f"{safe_text(row.get('singularity_code'))}",
                f"Calculation: {safe_text(row.get('calculation_log'))}",
                "",
                "Source Evidence:",
                safe_text(row.get("source_evidence")),
                "",
                "Engineering Remarks:",
                safe_text(row.get("remarks")),
                "",
            ]
        )

    return "\n".join(lines)

# =============================================================================
# STREAMLIT APPLICATION
# =============================================================================

def initialise_test_sheet_state() -> None:
    defaults = {
        "test_sheet_pdf_hash": "",
        "test_sheet_register": pd.DataFrame(columns=REGISTER_COLUMNS),
        "test_sheet_page_count": 0,
        "test_sheet_export_zip": None,
        "test_sheet_pdf_text_log": "",

        "test_sheet_pdf_extraction_summary": pd.DataFrame(
            columns=[
                "pdf_page",
                "extraction_method",
                "character_count",
                "word_count",
                "text_preview",
            ]
        ),

        "test_sheet_singularities": pd.DataFrame(
            columns=SINGULARITY_COLUMNS
        ),
        "test_sheet_variant_composition": pd.DataFrame(
            columns=VARIANT_COMPOSITION_COLUMNS
        ),

        "test_sheet_transmission_calculations": pd.DataFrame(
            columns=TRANSMISSION_CALCULATION_COLUMNS
        ),

        "test_sheet_invariant_mapping": pd.DataFrame(
            columns=INVARIANT_MAPPING_COLUMNS
        ),

        "test_sheet_rb_test_points": pd.DataFrame(
            columns=RB_TEST_COLUMNS
        ),

        "test_sheet_missing_subsections": [],

        "test_sheet_uploaded_document_summary": pd.DataFrame(
            columns=[
                "source_document",
                "source_document_hash",
                "pdf_page_count",
                "extracted_page_count",
            ]
        ),

        "test_sheet_organised_source_log": "",
    }

    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value

# =============================================================================
# MARKER-PDF AUDIT LOG / SUMMARY
# =============================================================================

def create_pdf_text_log(
    extracted_pages: List[Dict[str, Any]],
) -> str:
    """
    Create a complete Marker-PDF extraction audit log.
    """
    lines = [
        "=" * 110,
        "MARKER-PDF EXTRACTION AUDIT LOG",
        "=" * 110,
        "",
        "Extraction engine: Marker-PDF only.",
        "No Tesseract, OpenCV preprocessing, native-text fallback, or "
        "alternative OCR engine is used.",
        "",
    ]

    for page_data in extracted_pages:
        page_number = page_data["page_number"]
        extraction_method = page_data["extraction_method"]
        parser_text = safe_text(page_data.get("text", ""))
        audit_text = safe_text(page_data.get("audit_text", parser_text))

        lines.extend(
            [
                "=" * 110,
                f"PDF PAGE {page_number}",
                "=" * 110,
                f"Extraction Method: {extraction_method}",
                f"Parser Text Character Count: {len(parser_text)}",
                f"Parser Text Word Count: {len(parser_text.split())}",
                "",
                "PARSER-NORMALISED MARKER TEXT",
                "-" * 110,
                parser_text or "[NO TEXT EXTRACTED]",
                "",
                "MARKER-PDF RAW / AUDIT OUTPUT",
                "-" * 110,
                audit_text or "[NO AUDIT TEXT EXTRACTED]",
                "",
            ]
        )

    return "\n".join(lines)


def create_pdf_extraction_summary(
    extracted_pages: List[Dict[str, Any]],
) -> pd.DataFrame:
    """
    Create a concise per-page Marker-PDF extraction summary.
    """
    records: List[Dict[str, Any]] = []

    for page_data in extracted_pages:
        parser_text = safe_text(page_data.get("text", ""))
        audit_text = safe_text(page_data.get("audit_text", parser_text))

        records.append(
            {
                "pdf_page": page_data["page_number"],
                "extraction_method": page_data["extraction_method"],
                "character_count": len(parser_text),
                "word_count": len(parser_text.split()),
                "audit_character_count": len(audit_text),
                "text_preview": parser_text[:700],
            }
        )

    return pd.DataFrame(records)

def render_test_sheet_generator_app() -> None:
    initialise_test_sheet_state()

    st.title("ATC Low-Speed Dynamic Test Sheet Generator")

    st.warning(
        "Engineering control: this tool produces draft test sheets. "
        "All OCR output, calculated chainages, locations, variants, "
        "test applicability and approved project information must be "
        "engineering-reviewed before use."
    )

    st.info(
        "This application uses Marker-PDF only for layout-aware extraction of "
        "native-text and scanned/image-only Subdivision schedule pages."
    )

    with st.expander("Project Information", expanded=True):
        column_1, column_2 = st.columns(2)

        with column_1:
            project = st.text_input(
                "Project / Contract",
                key="test_sheet_project",
            )

            procedure_reference = st.text_input(
                "Procedure Reference",
                value=PROCEDURE_REFERENCE_DEFAULT,
                key="test_sheet_procedure_reference",
            )

        with column_2:
            procedure_title = st.text_input(
                "Procedure Title",
                value=PROCEDURE_TITLE_DEFAULT,
                key="test_sheet_procedure_title",
            )

            sheet_prefix = st.text_input(
                "Test Sheet Prefix",
                value=PROCEDURE_REFERENCE_DEFAULT,
                key="test_sheet_prefix",
            )

    project_info = {
        "project": project,
        "procedure_reference": procedure_reference,
        "procedure_title": procedure_title,
        "sheet_prefix": sheet_prefix or PROCEDURE_REFERENCE_DEFAULT,
    }

    st.markdown("## 1. Upload Source Documents")

    st.caption(
        "Upload all available source documents. The application can combine "
        "Appendix J / Subdivision schedules, Variant Composition, Invariant "
        "Mapping, Transmission / Anticipation calculations, Appendix B test "
        "matrices and approved test-plan PDFs."
    )

    uploaded_pdfs = st.file_uploader(
        "Upload Appendix J / SACEM Subdivision / Test Plan PDF document(s)",
        type=["pdf"],
        accept_multiple_files=True,
        key="test_sheet_source_pdfs",
    )

    if not uploaded_pdfs:
        st.info(
            "Upload one or more PDFs containing Appendix J / Subdivision "
            "schedules and, where available, the approved Appendix B test "
            "matrix / test plan."
        )
        return

    uploaded_document_data: List[Dict[str, Any]] = []
    combined_hash_input = bytearray()

    for uploaded_pdf in uploaded_pdfs:
        pdf_bytes = uploaded_pdf.getvalue()
        pdf_size_mb = len(pdf_bytes) / (1024 * 1024)

        if pdf_size_mb > MAX_PDF_SIZE_MB:
            st.error(
                f"'{uploaded_pdf.name}' is {pdf_size_mb:.1f} MB. "
                f"Maximum supported size per PDF is {MAX_PDF_SIZE_MB} MB."
            )
            return

        document_hash = get_file_hash(pdf_bytes)

        uploaded_document_data.append(
            {
                "document_name": uploaded_pdf.name,
                "pdf_bytes": pdf_bytes,
                "document_hash": document_hash,
                "pdf_size_mb": pdf_size_mb,
            }
        )

        combined_hash_input.extend(document_hash.encode("utf-8"))

    # One hash for the complete uploaded document set.
    current_pdf_hash = get_file_hash(bytes(combined_hash_input))

    # Reset all results when the uploaded document set changes.
    if current_pdf_hash != st.session_state["test_sheet_pdf_hash"]:
        st.session_state["test_sheet_pdf_hash"] = current_pdf_hash

        st.session_state["test_sheet_register"] = pd.DataFrame(
            columns=REGISTER_COLUMNS
        )

        st.session_state["test_sheet_page_count"] = 0
        st.session_state["test_sheet_export_zip"] = None
        st.session_state["test_sheet_pdf_text_log"] = ""
        st.session_state["test_sheet_organised_source_log"] = ""

        st.session_state["test_sheet_singularities"] = pd.DataFrame(
            columns=SINGULARITY_COLUMNS
        )

        st.session_state["test_sheet_variant_composition"] = pd.DataFrame(
            columns=VARIANT_COMPOSITION_COLUMNS
        )

        st.session_state["test_sheet_transmission_calculations"] = pd.DataFrame(
            columns=TRANSMISSION_CALCULATION_COLUMNS
        )

        st.session_state["test_sheet_invariant_mapping"] = pd.DataFrame(
            columns=INVARIANT_MAPPING_COLUMNS
        )

        st.session_state["test_sheet_rb_test_points"] = pd.DataFrame(
            columns=RB_TEST_COLUMNS
        )

        st.session_state["test_sheet_missing_subsections"] = []

        st.session_state["test_sheet_uploaded_document_summary"] = pd.DataFrame(
            columns=[
                "source_document",
                "source_document_hash",
                "pdf_page_count",
                "extracted_page_count",
            ]
        )

        st.session_state["test_sheet_pdf_extraction_summary"] = pd.DataFrame(
            columns=[
                "pdf_page",
                "extraction_method",
                "character_count",
                "word_count",
                "text_preview",
            ]
        )

    # -------------------------------------------------------------------------
    # EXTRACTION BUTTON
    # -------------------------------------------------------------------------
    if st.button(
        "Extract Low-Speed Test Points",
        type="primary",
        use_container_width=True,
        key="test_sheet_extract_button",
    ):
        progress_text = st.empty()
        progress_bar = st.progress(0)

        try:
            progress_text.info(
                "Reading PDF pages with Marker-PDF..."
            )

            # -----------------------------------------------------------------
            # 1. Extract native PDF text or OCR text from every PDF page.
            # -----------------------------------------------------------------
            all_pages: List[str] = []
            all_extracted_pages: List[Dict[str, Any]] = []
            document_summary_records: List[Dict[str, Any]] = []

            for document_data in uploaded_document_data:
                document_name = document_data["document_name"]
                document_hash = document_data["document_hash"]
                document_bytes = document_data["pdf_bytes"]

                progress_text.info(
                    f"Reading '{document_name}' with Marker-PDF..."
                )

                document_pages, document_extracted_pages = (
                    extract_pdf_text_pages(document_bytes)
                )

                document_summary_records.append(
                    {
                        "source_document": document_name,
                        "source_document_hash": document_hash,
                        "pdf_page_count": len(document_pages),
                        "extracted_page_count": len(document_extracted_pages),
                    }
                )

                # Add parser text from this source PDF.
                all_pages.extend(document_pages)

                # Retain document name and original page number in audit data.
                for source_page_data in document_extracted_pages:
                    page_record = dict(source_page_data)

                    page_record["source_document"] = document_name
                    page_record["source_document_hash"] = document_hash
                    page_record["source_document_page"] = page_record.get(
                        "page_number",
                        "",
                    )

                    # Global page sequence across all uploaded PDFs.
                    page_record["page_number"] = (
                        len(all_extracted_pages) + 1
                    )

                    all_extracted_pages.append(page_record)

            pages = all_pages
            extracted_pages = all_extracted_pages

            st.session_state["test_sheet_page_count"] = len(pages)

            st.session_state["test_sheet_uploaded_document_summary"] = (
                pd.DataFrame(document_summary_records)
            )

            st.session_state["test_sheet_page_count"] = len(pages)

            # Complete raw native/OCR extraction audit log.
            st.session_state["test_sheet_pdf_text_log"] = (
                create_pdf_text_log(extracted_pages)
            )

            # Short per-page audit summary.
            st.session_state["test_sheet_pdf_extraction_summary"] = (
                create_pdf_extraction_summary(extracted_pages)
            )

            # -----------------------------------------------------------------
            # 2. Extract all Singularities schedule rows.
            #
            # This table retains:
            # - Sub-section reference
            # - Absolute K.P.
            # - Sub-section-start K.P.
            # - Calculated local abscissa
            # - Singularity code/name
            # - Associated variant/source evidence
            # -----------------------------------------------------------------
            progress_text.info(
                "Extracting Singularities schedule rows and calculating "
                "local abscissae..."
            )

            singularities = extract_singularities_table(pages)

            st.session_state["test_sheet_singularities"] = singularities

            # -----------------------------------------------------------------
            # 3. Extract Variant Composition records.
            #
            # This table retains:
            # - Sub-section
            # - Route
            # - Rank
            # - Participating rank / variants
            # - Anticipated rank / variants
            # -----------------------------------------------------------------
            progress_text.info(
                "Extracting Variant Composition records, routes and ranks..."
            )

            variant_composition = extract_variant_composition_table(pages)

            st.session_state["test_sheet_variant_composition"] = (
                variant_composition
            )
            progress_text.info(
                "Extracting transmission and anticipation calculation records..."
            )

            transmission_calculations = (
                extract_transmission_calculation_table(pages)
            )

            st.session_state[
                "test_sheet_transmission_calculations"
            ] = transmission_calculations

            progress_text.info(
                "Extracting invariant decimal / hexadecimal branch mappings..."
            )

            invariant_mapping = extract_invariant_mapping_table(pages)

            st.session_state["test_sheet_invariant_mapping"] = (
                invariant_mapping
            )

            progress_text.info(
                "Extracting RB / MTIB / STIB / relocalisation beacon points..."
            )

            rb_test_points = extract_rb_test_points(singularities)

            st.session_state["test_sheet_rb_test_points"] = rb_test_points

            # -----------------------------------------------------------------
            # 4. Create readable text table / audit log.
            # -----------------------------------------------------------------
            st.session_state["test_sheet_organised_source_log"] = (
                create_organised_source_log(
                    singularities=singularities,
                    variant_composition=variant_composition,
                    transmission_calculations=transmission_calculations,
                )
            )

            # -----------------------------------------------------------------
            # 5. Extract applicable low-speed dynamic test points.
            # -----------------------------------------------------------------
            progress_text.info(
                f"PDF loaded: {len(pages)} page(s). "
                "Identifying low-speed test points..."
            )

            register = extract_test_register_from_pdf(
                pages=pages,
                progress_bar=progress_bar,
                progress_text=progress_text,
            )

            register = enrich_register_with_transmission_data(
                register=register,
                transmission_calculations=transmission_calculations,
            )

            register = ensure_register_numeric_columns(register)

            register = enrich_register_execution_plan(
                register=register,
                singularities=singularities,
                variant_composition=variant_composition,
                transmission_calculations=transmission_calculations,
                invariant_mapping=invariant_mapping,
            )

            missing_subsections = find_missing_referenced_subsections(
                singularities=singularities,
                transmission_calculations=transmission_calculations,
                invariant_mapping=invariant_mapping,
            )

            st.session_state["test_sheet_missing_subsections"] = (
                missing_subsections
            )

            # Apply source-document completeness status to each draft sheet.
            for index, register_row in register.iterrows():
                issues: List[str] = []

                participating_subsection = safe_text(
                    register_row.get("participating_subsections")
                )

                anticipated_subsections = [
                    safe_text(value)
                    for value in safe_text(
                        register_row.get("anticipated_subsections")
                    ).split(",")
                    if safe_text(value)
                ]

                missing_for_record = [
                    subsection
                    for subsection in anticipated_subsections
                    if subsection in missing_subsections
                ]

                if missing_for_record:
                    issues.append(
                        "Missing Appendix J / invariant source for anticipated "
                        "sub-section(s): "
                        + ", ".join(missing_for_record)
                    )

                if not participating_subsection:
                    issues.append(
                        "Participating sub-section was not identified"
                    )

                if not safe_text(
                    register_row.get("participating_variant_hex")
                ):
                    issues.append(
                        "Participating invariant / hexadecimal branch mapping "
                        "was not found"
                    )

                if anticipated_subsections and not safe_text(
                    register_row.get("anticipated_variant_hex")
                ):
                    issues.append(
                        "Anticipated invariant / hexadecimal branch mapping "
                        "was not found"
                    )

                if pd.isna(register_row.get("abscissa_m")):
                    issues.append(
                        "Local abscissa could not be calculated"
                    )

                if (
                    safe_text(
                        register_row.get(
                            "test_identification_source"
                        )
                    )
                    == "Generic singularity / keyword inference"
                ):
                    issues.append(
                        "Approved Appendix B / test-plan mapping has not "
                        "yet been extracted"
                    )

                if issues:
                    register.at[index, "data_completeness_status"] = (
                        "Incomplete / draft source data"
                    )

                    register.at[index, "missing_source_documents"] = (
                        "; ".join(issues)
                    )

                    register.at[index, "generation_eligibility"] = (
                        "Draft only - engineering review and/or additional "
                        "source document required"
                    )

                else:
                    register.at[index, "data_completeness_status"] = (
                        "Source data available"
                    )

                    register.at[index, "missing_source_documents"] = ""

                    register.at[index, "generation_eligibility"] = (
                        "Eligible for engineering review"
                    )

            st.session_state["test_sheet_register"] = register
            st.session_state["test_sheet_export_zip"] = None

            progress_bar.progress(100)

            # -----------------------------------------------------------------
            # 6. Final status message.
            # -----------------------------------------------------------------
            summary_message = (
                f"PDF pages: {len(pages)} | "
                f"Singularity rows: {len(singularities)} | "
                f"Variant Composition records: {len(variant_composition)} | "
                f"Transmission route records: {len(transmission_calculations)} | "
                f"Low-Speed test records: {len(register)}"
            )

            if register.empty:
                progress_text.warning(
                    "Extraction completed, but no low-speed test points were "
                    "identified. Review the raw OCR text and organised source "
                    f"tables. {summary_message}"
                )
            else:
                progress_text.success(
                    f"Extraction completed successfully. {summary_message}"
                )

        except fitz.FileDataError:
            progress_bar.empty()

            progress_text.error(
                "The uploaded file cannot be opened as a valid PDF. "
                "Please upload a readable, non-corrupted PDF."
            )

        except Exception as exc:
            progress_bar.empty()

            progress_text.error(
                f"PDF extraction failed: {type(exc).__name__}: {exc}"
            )

            st.exception(exc)

    # -------------------------------------------------------------------------
    # EXTRACTED TEXT LOG
    # This is intentionally positioned directly BELOW the extraction button.
    # It is shown whether or not test points were found.
    # -------------------------------------------------------------------------
    pdf_text_log = st.session_state.get(
        "test_sheet_pdf_text_log",
        "",
    )

    pdf_extraction_summary = st.session_state.get(
        "test_sheet_pdf_extraction_summary",
        pd.DataFrame(),
    )

    # Always retrieve source tables from session state here.
    # They are needed later for Excel export, even if the raw OCR log is empty.
    singularities = st.session_state.get(
        "test_sheet_singularities",
        pd.DataFrame(columns=SINGULARITY_COLUMNS),
    )

    variant_composition = st.session_state.get(
        "test_sheet_variant_composition",
        pd.DataFrame(columns=VARIANT_COMPOSITION_COLUMNS),
    )
    transmission_calculations = st.session_state.get(
        "test_sheet_transmission_calculations",
        pd.DataFrame(columns=TRANSMISSION_CALCULATION_COLUMNS),
    )
    invariant_mapping = st.session_state.get(
        "test_sheet_invariant_mapping",
        pd.DataFrame(columns=INVARIANT_MAPPING_COLUMNS),
    )

    rb_test_points = st.session_state.get(
        "test_sheet_rb_test_points",
        pd.DataFrame(columns=RB_TEST_COLUMNS),
    )

    missing_subsections = st.session_state.get(
        "test_sheet_missing_subsections",
        [],
    )

    uploaded_document_summary = st.session_state.get(
        "test_sheet_uploaded_document_summary",
        pd.DataFrame(),
    )
    organised_source_log = st.session_state.get(
        "test_sheet_organised_source_log",
        "",
    )

    if pdf_text_log:
        st.divider()
        st.markdown("### Extracted Marker-PDF Text Log")

        if not uploaded_document_summary.empty:
            st.markdown("#### Uploaded Source Documents")

            st.dataframe(
                uploaded_document_summary,
                use_container_width=True,
                hide_index=True,
            )

        st.caption(
            "This section shows the complete text extracted from the uploaded "
            "PDF. Each page is identified as native PDF text extraction or OCR "
            "extraction. Review this output if expected test points are missing."
        )

        if not pdf_extraction_summary.empty:
            st.markdown("#### Per-Page Extraction Summary")

            st.dataframe(
                pdf_extraction_summary,
                use_container_width=True,
                hide_index=True,
            )

        st.markdown("### Organised Source Tables")

        tab_1, tab_2, tab_3, tab_4, tab_5, tab_6 = st.tabs(
            [
                "Singularities",
                "Variant Composition",
                "Transmission / Anticipation",
                "Invariant / Branch Mapping",
                "RB / Beacon Test Points",
                "Organised TXT Log",
            ]
        )

        with tab_1:
            st.caption(
                "Each singularity is shown with original absolute K.P., "
                "detected sub-section start K.P. and calculated local abscissa."
            )

            st.dataframe(
                singularities,
                use_container_width=True,
                hide_index=True,
            )

            st.download_button(
                "Download Singularities CSV",
                data=singularities.to_csv(index=False).encode("utf-8"),
                file_name=clean_filename(
                    f"{project_info['sheet_prefix']}_Singularities.csv"
                ),
                mime="text/csv",
                use_container_width=True,
            )

        with tab_2:
            st.caption(
                "Variant Composition records are grouped using the detected "
                "sub-section, route, rank, participating and anticipated variant data."
            )

            st.dataframe(
                variant_composition,
                use_container_width=True,
                hide_index=True,
            )

            st.download_button(
                "Download Variant Composition CSV",
                data=variant_composition.to_csv(index=False).encode("utf-8"),
                file_name=clean_filename(
                    f"{project_info['sheet_prefix']}_Variant_Composition.csv"
                ),
                mime="text/csv",
                use_container_width=True,
            )

        with tab_3:
            st.caption(
                "Transmission-time and anticipation-distance calculation "
                "records, including route branches and anticipated branches."
            )

            st.dataframe(
                transmission_calculations,
                use_container_width=True,
                hide_index=True,
            )

            st.download_button(
                "Download Transmission / Anticipation CSV",
                data=transmission_calculations.to_csv(
                    index=False
                ).encode("utf-8"),
                file_name=clean_filename(
                    f"{project_info['sheet_prefix']}_"
                    f"Transmission_Anticipation.csv"
                ),
                mime="text/csv",
                use_container_width=True,
            )

        with tab_4:
            st.caption(
                "Invariant / loop mapping extracted from uploaded source pages. "
                "This maps sub-sections to decimal and hexadecimal identifiers."
            )

            st.dataframe(
                invariant_mapping,
                use_container_width=True,
                hide_index=True,
            )

            st.download_button(
                "Download Invariant / Branch Mapping CSV",
                data=invariant_mapping.to_csv(
                    index=False
                ).encode("utf-8"),
                file_name=clean_filename(
                    f"{project_info['sheet_prefix']}_"
                    f"Invariant_Branch_Mapping.csv"
                ),
                mime="text/csv",
                use_container_width=True,
            )

        with tab_5:
            st.caption(
                "RB, MTIB, STIB and relocalisation-beacon points extracted "
                "from the uploaded singularity schedules."
            )

            st.warning(
                "RB / beacon points are draft extraction results and require "
                "engineering verification before test-sheet issue."
            )

            st.dataframe(
                rb_test_points,
                use_container_width=True,
                hide_index=True,
            )

            st.download_button(
                "Download RB / Beacon Test Points CSV",
                data=rb_test_points.to_csv(
                    index=False
                ).encode("utf-8"),
                file_name=clean_filename(
                    f"{project_info['sheet_prefix']}_"
                    f"RB_Beacon_Test_Points.csv"
                ),
                mime="text/csv",
                use_container_width=True,
            )

        with tab_6:
            st.text_area(
                "Organised source extraction log",
                value=organised_source_log,
                height=600,
                disabled=True,
            )

            st.download_button(
                "Download Organised Source Log",
                data=organised_source_log.encode("utf-8"),
                file_name=clean_filename(
                    f"{project_info['sheet_prefix']}_Organised_Source_Log.txt"
                ),
                mime="text/plain",
                use_container_width=True,
            )

        st.download_button(
            "Download Full Marker-PDF Extraction Log",
            data=pdf_text_log.encode("utf-8"),
            file_name=clean_filename(
                f"{project_info['sheet_prefix']}_PDF_Text_Extraction_Log.txt"
            ),
            mime="text/plain",
            use_container_width=True,
            key="test_sheet_download_pdf_text_log",
        )

        with st.expander(
            "Show Full Extracted PDF Text",
            expanded=True,
        ):
            st.text_area(
                "Full extracted PDF text",
                value=pdf_text_log,
                height=650,
                disabled=True,
                key="test_sheet_pdf_text_preview",
            )

        st.divider()

    if missing_subsections:
        st.warning(
            "Additional source documents are required. Route / anticipation "
            "data references sub-sections for which no matching singularity "
            "schedule or invariant mapping was found in the uploaded PDFs."
        )

        missing_document_dataframe = pd.DataFrame(
            {
                "referenced_subsection": missing_subsections,
                "required_upload": [
                    (
                        "Please upload the Appendix J / SACEM Subdivision "
                        "schedule, invariant mapping and approved test-plan "
                        "pages for this sub-section."
                    )
                    for _ in missing_subsections
                ],
                "status": [
                    "Additional source document required"
                    for _ in missing_subsections
                ],
            }
        )

        st.dataframe(
            missing_document_dataframe,
            use_container_width=True,
            hide_index=True,
        )

    # -------------------------------------------------------------------------
    # TEST REGISTER
    # -------------------------------------------------------------------------
    register = st.session_state["test_sheet_register"]

    if register.empty:
        st.warning(
            "Click 'Extract Low-Speed Test Points' to create the draft register. "
            "The extracted PDF/OCR text log above can still be reviewed and "
            "downloaded even if no test points were detected."
        )
        return

    metric_1, metric_2, metric_3 = st.columns(3)

    metric_1.metric("Draft Test Sheets", len(register))
    metric_2.metric("PDF Pages", st.session_state["test_sheet_page_count"])
    metric_3.metric("Test Types Detected", register["test_code"].nunique())

    st.markdown("### Detected Draft Test-Sheet Candidates")

    candidate_summary = (
        register.groupby(
            ["test_code", "test_id", "test_name"],
            dropna=False,
        )
        .size()
        .reset_index(name="candidate_count")
        .sort_values(
            by=["test_code", "test_name"],
            na_position="last",
        )
    )

    st.dataframe(
        candidate_summary,
        use_container_width=True,
        hide_index=True,
    )

    st.caption(
        "These are draft candidates detected from the uploaded source data. "
        "Select only the applicable test sheets after engineering review."
    )
    candidate_display_columns = [
        "selected_for_generation",
        "test_code",
        "test_id",
        "test_name",
        "subsection",
        "branch",
        "direction",
        "event_name",
        "track_circuit",
        "associated_variant",
        "absolute_abscissa_m",
        "abscissa_m",
        "participating_variant_hex",
        "anticipated_variant_hex",
        "data_completeness_status",
        "generation_eligibility",
        "source_page",
        "row_number",
    ]

    candidate_display_columns = [
        column
        for column in candidate_display_columns
        if column in register.columns
    ]

    with st.expander(
        "Show All Detected Test-Sheet Candidates",
        expanded=True,
    ):
        st.dataframe(
            register[candidate_display_columns],
            use_container_width=True,
            hide_index=True,
        )

    st.markdown("## 2. Review and Approve Test Register")

    reviewed_register = st.data_editor(
        register,
        use_container_width=True,
        hide_index=True,
        num_rows="dynamic",
        key="test_sheet_register_editor",
        column_config={
            "selected_for_generation": st.column_config.CheckboxColumn(
                "Select for Generation",
                help=(
                    "Select this candidate after engineering review. "
                    "Only selected and approved records are included in "
                    "DOCX/TXT export."
                ),
                default=False,
            ),

            "test_identification_source": st.column_config.TextColumn(
                "Test Identification Source",
                width="large",
            ),

            "data_completeness_status": st.column_config.TextColumn(
                "Source Completeness",
                width="large",
            ),

            "missing_source_documents": st.column_config.TextColumn(
                "Missing Source Documents",
                width="large",
            ),

            "generation_eligibility": st.column_config.TextColumn(
                "Generation Eligibility",
                width="large",
            ),
            "test_code": st.column_config.SelectboxColumn(
                "Test Code",
                options=list(TEST_RULES.keys()),
                required=True,
            ),
            "abscissa_m": st.column_config.NumberColumn(
                "Calculated Local Abscissa (m)",
                format="%.3f",
            ),
            "absolute_abscissa_m": st.column_config.NumberColumn(
                "Absolute Schedule Chainage (m)",
                format="%.3f",
            ),
            "subsection_start_abscissa_m": st.column_config.NumberColumn(
                "Sub-section Start Chainage (m)",
                format="%.3f",
            ),
            "inter_singularity_m": st.column_config.NumberColumn(
                "Inter-Singularity (m)",
                format="%.3f",
            ),
            "review_status": st.column_config.SelectboxColumn(
                "Review Status",
                options=[
                    "To be reviewed",
                    "Engineering review required",
                    "Approved for generation",
                    "Engineering override approved",
                    "Not applicable",
                ],
            ),
            "source_evidence": st.column_config.TextColumn(
                "Source Evidence",
                width="large",
            ),
            "calculation_log": st.column_config.TextColumn(
                "Calculation Log",
                width="large",
            ),
            "remarks": st.column_config.TextColumn(
                "Engineering Remarks",
                width="large",
            ),
            "branch": st.column_config.TextColumn(
                "Branch Number",
                width="medium",
            ),

            "participating_variant": st.column_config.TextColumn(
                "Participating Variant",
                width="large",
            ),

            "anticipated_variant": st.column_config.TextColumn(
                "Anticipated Variant",
                width="large",
            ),

            "participating_subsections": st.column_config.TextColumn(
                "Participating Sub-section(s)",
                width="large",
            ),

            "anticipated_subsections": st.column_config.TextColumn(
                "Anticipated Sub-section(s)",
                width="large",
            ),

            "participating_branches": st.column_config.TextColumn(
                "Participating Branch(es)",
                width="large",
            ),

            "anticipated_branches": st.column_config.TextColumn(
                "Anticipated Branch(es)",
                width="large",
            ),

            "track_circuit": st.column_config.TextColumn(
                "Track Circuit",
            ),

            "station_number": st.column_config.TextColumn(
                "Station Number",
            ),

            "return_channel_number": st.column_config.TextColumn(
                "Return Channel Number",
            ),

            "change_of_end_reference": st.column_config.TextColumn(
                "Change of End Reference",
                width="large",
            ),
            "participating_variant_rank": st.column_config.TextColumn(
                "Participating Variant Rank",
            ),

            "participating_variant_number": st.column_config.TextColumn(
                "Participating Variant Number",
            ),

            "participating_variant_hex": st.column_config.TextColumn(
                "Participating Variant Hex",
            ),

            "participating_abscissa_m": st.column_config.NumberColumn(
                "Participating Abscissa (m)",
                format="%.3f",
            ),

            "participating_branch": st.column_config.TextColumn(
                "Participating Branch",
                width="medium",
            ),

            "anticipated_variant_rank": st.column_config.TextColumn(
                "Anticipated Variant Rank",
            ),

            "anticipated_variant_number": st.column_config.TextColumn(
                "Anticipated Variant Number",
            ),

            "anticipated_variant_hex": st.column_config.TextColumn(
                "Anticipated Variant Hex",
            ),

            "anticipated_abscissa_m": st.column_config.NumberColumn(
                "Anticipated Abscissa (m)",
                format="%.3f",
            ),

            "anticipated_branch": st.column_config.TextColumn(
                "Anticipated Branch",
                width="medium",
            ),

            "planning_confidence": st.column_config.TextColumn(
                "Automatic Planning Result",
                width="large",
            ),

            "planning_review_status": st.column_config.SelectboxColumn(
                "Planning Review",
                options=[
                    "Engineering review required",
                    "Route selection required",
                    "Reviewed",
                    "Approved",
                ],
            ),
        },
    )

    reviewed_register = apply_test_details(reviewed_register)

    reviewed_register = ensure_register_numeric_columns(
        reviewed_register
    )

    st.session_state["test_sheet_register"] = reviewed_register

    st.markdown("### Abscissa Calculation and OCR Audit Log")

    calculation_columns = [
        "test_code",
        "test_name",
        "subsection",
        "source_page",
        "row_number",
        "absolute_abscissa_m",
        "subsection_start_abscissa_m",
        "abscissa_m",
        "calculation_log",
        "source_evidence",
    ]

    available_calculation_columns = [
        column
        for column in calculation_columns
        if column in reviewed_register.columns
    ]

    st.dataframe(
        reviewed_register[available_calculation_columns],
        use_container_width=True,
        hide_index=True,
    )

    approved_register = reviewed_register[
        reviewed_register["selected_for_generation"].fillna(False)
        & reviewed_register["review_status"].isin(
            [
                "Approved for generation",
                "Engineering override approved",
            ]
        )
        & reviewed_register["test_code"].isin(TEST_RULES.keys())
    ].copy()

    selected_count = int(
        reviewed_register["selected_for_generation"]
        .fillna(False)
        .sum()
    )

    approved_count = len(approved_register)

    selection_column_1, selection_column_2 = st.columns(2)

    selection_column_1.metric(
        "Selected Test Sheets",
        selected_count,
    )

    selection_column_2.metric(
        "Selected and Approved for Generation",
        approved_count,
    )

    st.markdown("## 3. Download Register, Text Logs and Test Sheets")

    excel_bytes = create_excel_bytes(
        register=reviewed_register,
        project_info=project_info,
        singularities=singularities,
        variant_composition=variant_composition,
        transmission_calculations=transmission_calculations,
    )

    full_register_text = create_register_text(
        register=reviewed_register,
        project_info=project_info,
    )

    column_1, column_2, column_3, column_4 = st.columns(4)

    with column_1:
        st.download_button(
            "Download Excel Register",
            data=excel_bytes,
            file_name=clean_filename(
                f"{project_info['sheet_prefix']}_Subdivision_Test_Register.xlsx"
            ),
            mime=(
                "application/vnd.openxmlformats-officedocument."
                "spreadsheetml.sheet"
            ),
            use_container_width=True,
        )

    with column_2:
        st.download_button(
            "Download CSV Register",
            data=reviewed_register.to_csv(index=False).encode("utf-8"),
            file_name=clean_filename(
                f"{project_info['sheet_prefix']}_Subdivision_Test_Register.csv"
            ),
            mime="text/csv",
            use_container_width=True,
        )

    with column_3:
        st.download_button(
            "Download Full TXT Register / Audit Log",
            data=full_register_text.encode("utf-8"),
            file_name=clean_filename(
                f"{project_info['sheet_prefix']}_"
                f"Subdivision_Test_Register_and_Audit_Log.txt"
            ),
            mime="text/plain",
            use_container_width=True,
        )

    with column_4:
        if approved_register.empty:
            st.button(
                "Generate DOCX + TXT ZIP",
                disabled=True,
                use_container_width=True,
            )
        else:
            if st.button(
                f"Generate {len(approved_register)} DOCX + TXT Test Sheet(s)",
                type="primary",
                use_container_width=True,
            ):
                progress_text = st.empty()
                progress_bar = st.progress(0)

                try:
                    export_zip = create_test_sheet_export_zip(
                        register=approved_register,
                        project_info=project_info,
                        pdf_text_log=st.session_state.get(
                            "test_sheet_pdf_text_log",
                            "",
                        ),
                        singularities=singularities,
                        variant_composition=variant_composition,
                        transmission_calculations=transmission_calculations,
                        organised_source_log=organised_source_log,
                        progress_bar=progress_bar,
                        progress_text=progress_text,
                    )
                    st.session_state["test_sheet_export_zip"] = export_zip

                except Exception as exc:
                    progress_text.error(
                        f"Export generation failed: {type(exc).__name__}: {exc}"
                    )
                    st.exception(exc)

    export_zip = st.session_state.get("test_sheet_export_zip")

    if export_zip:
        st.download_button(
            "Download DOCX + TXT Test Sheets ZIP",
            data=export_zip,
            file_name=clean_filename(
                f"{project_info['sheet_prefix']}_ATC_Low_Speed_Test_Sheets.zip"
            ),
            mime="application/zip",
            use_container_width=True,
        )
