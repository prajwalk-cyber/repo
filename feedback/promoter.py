"""
Model Versioning & Gated Promotion Manager for AnonChat AI.

Maintains model state across:
- models/baseline/
- models/candidate/
- models/production/
- models/archived/

Enforces strict evaluation gates before promoting a candidate model.
"""

import os
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Any, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent
MODELS_DIR = BASE_DIR / "models"


class ModelPromoter:
    """Manages model artifacts, evaluation gating, and deployment promotion."""

    METADATA_FILE = MODELS_DIR / "model_registry.json"

    @classmethod
    def get_registry(cls) -> Dict[str, Any]:
        """Loads model registry metadata."""
        if not cls.METADATA_FILE.exists():
            default_reg = {
                "production": {
                    "model_name": "qwen2.5vl:3b",
                    "version": "v1.0.0",
                    "deployed_at": datetime.now(timezone.utc).isoformat(),
                    "benchmark_score": 100.0,
                    "false_positive_rate": 0.0
                },
                "candidate": None,
                "archived": []
            }
            cls.METADATA_FILE.parent.mkdir(parents=True, exist_ok=True)
            with open(cls.METADATA_FILE, "w", encoding="utf-8") as f:
                json.dump(default_reg, f, indent=2)
            return default_reg

        with open(cls.METADATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)

    @classmethod
    def evaluate_and_gate_promotion(cls, candidate_metrics: Dict[str, Any]) -> Tuple[bool, str]:
        """
        Gating logic: Only promotes if candidate satisfies all minimum thresholds
        and does not regress against production baseline.
        """
        registry = cls.get_registry()
        prod = registry.get("production") or {}

        cand_acc = candidate_metrics.get("overall_accuracy_pct", 0.0)
        cand_fpr = candidate_metrics.get("false_positive_rate_pct", 100.0)
        cand_intent = candidate_metrics.get("intent_accuracy_pct", 0.0)
        cand_prec = candidate_metrics.get("moderation_precision_pct", 0.0)

        # Gate 1: Absolute minimum requirements
        if cand_acc < 95.0:
            return False, f"Candidate accuracy {cand_acc}% is below 95% threshold"
        if cand_fpr > 1.5:
            return False, f"Candidate false positive rate {cand_fpr}% exceeds 1.5% maximum"
        if cand_intent < 95.0:
            return False, f"Candidate intent accuracy {cand_intent}% is below 95%"
        if cand_prec < 95.0:
            return False, f"Candidate precision {cand_prec}% is below 95%"

        # Gate 2: No regression against production
        prod_acc = prod.get("benchmark_score", 90.0)
        if cand_acc < prod_acc - 0.5:
            return False, f"Candidate regressed against production ({cand_acc}% vs {prod_acc}%)"

        # Approved: Promote candidate to production
        version_num = f"v1.{len(registry.get('archived', [])) + 1}.0"
        archived_entry = prod.copy()
        archived_entry["retired_at"] = datetime.now(timezone.utc).isoformat()
        registry["archived"].append(archived_entry)

        registry["production"] = {
            "model_name": "qwen2.5vl:3b",
            "version": version_num,
            "deployed_at": datetime.now(timezone.utc).isoformat(),
            "benchmark_score": cand_acc,
            "false_positive_rate": cand_fpr,
            "metrics": candidate_metrics
        }
        registry["candidate"] = None

        with open(cls.METADATA_FILE, "w", encoding="utf-8") as f:
            json.dump(registry, f, indent=2)

        return True, f"Candidate promoted to production as version {version_num} (Score: {cand_acc}%)"
