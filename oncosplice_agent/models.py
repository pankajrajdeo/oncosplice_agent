"""Validated identifier registry for the OncoSplice Agent."""
from __future__ import annotations

from dataclasses import dataclass


CANCER_CODES = frozenset([
    "blca", "brca", "cesc", "coad", "esca", "gbm", "hnsc",
    "kich", "kirc", "lgg", "lihc", "luad", "lusc", "ov",
    "paad", "pcpg", "prad", "read", "sarc", "skcm", "stad",
    "tgct", "thca", "ucec", "gtex",
])

CANCER_NAMES = {
    "blca": "Bladder Urothelial Carcinoma",
    "brca": "Breast Invasive Carcinoma",
    "cesc": "Cervical & Endocervical Cancer",
    "coad": "Colon Adenocarcinoma",
    "esca": "Esophageal Carcinoma",
    "gbm": "Glioblastoma Multiforme",
    "hnsc": "Head & Neck Squamous Cell Carcinoma",
    "kich": "Kidney Chromophobe",
    "kirc": "Kidney Renal Clear Cell Carcinoma",
    "lgg": "Brain Lower Grade Glioma",
    "lihc": "Liver Hepatocellular Carcinoma",
    "luad": "Lung Adenocarcinoma",
    "lusc": "Lung Squamous Cell Carcinoma",
    "ov": "Ovarian Serous Cystadenocarcinoma",
    "paad": "Pancreatic Adenocarcinoma",
    "pcpg": "Pheochromocytoma & Paraganglioma",
    "prad": "Prostate Adenocarcinoma",
    "read": "Rectum Adenocarcinoma",
    "sarc": "Sarcoma",
    "skcm": "Skin Cutaneous Melanoma",
    "stad": "Stomach Adenocarcinoma",
    "tgct": "Testicular Germ Cell Tumors",
    "thca": "Thyroid Carcinoma",
    "ucec": "Uterine Corpus Endometrial Carcinoma",
    "gtex": "GTEx Normal Tissue Reference",
}

# `kirp` is present only in cross-cancer tables (`survival`, `cluster_annotation`)
# and has no per-cohort 5-table family, so it is intentionally excluded.

SUBTYPE_FIELDS = frozenset([
    "histological_type",
    "subtype_integrative",
    "immune_subtype",
])


@dataclass(slots=True)
class StepResult:
    operation: str
    sql_executed: str
    raw_result: str
    row_count: int = 0
