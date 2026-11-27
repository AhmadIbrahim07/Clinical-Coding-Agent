"""
Unit Tests for Continuous Learning Feedback Store
"""

from src.feedback.store import FeedbackStore, FeedbackItem
import tempfile
from pathlib import Path


def test_feedback_store_and_export():
    with tempfile.TemporaryDirectory() as tmpdir:
        store = FeedbackStore(data_file=Path(tmpdir) / "test_feedback.jsonl")

        # Record a coder override
        item = FeedbackItem(
            document_id="DOC-TEST-1",
            reviewer_id="CODER-PRIYA",
            reviewer_role="coder",
            item_type="diagnosis_code",
            original_value="E11.9 (Type 2 diabetes unspecified)",
            corrected_value="E11.22 (T2DM with CKD)",
            reason_code="MORE_SPECIFIC_COMBINATION_CODE",
            source_text_span="T2DM with CKD stage 3"
        )
        rec = store.record_feedback(item)
        assert rec["feedback_id"] is not None

        # Check stats
        stats = store.get_statistics()
        assert stats["total_overrides_recorded"] == 1
        assert stats["overrides_by_role"]["coder"] == 1

        # Check fine-tuning dataset export
        dataset = store.export_fine_tuning_dataset()
        assert len(dataset) == 1
        assert "T2DM with CKD stage 3" in dataset[0]["prompt"]
        assert "E11.22" in dataset[0]["completion"]


if __name__ == "__main__":
    test_feedback_store_and_export()
    print("All Continuous Learning Feedback tests passed successfully!")
