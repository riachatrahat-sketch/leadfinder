"""Lead processing pipeline: Normalize → Dedupe → Email Find → Email Verify → Store."""
from leadfinder.pipeline.pipeline import LeadPipeline, PipelineOptions, PipelineResult

__all__ = ["LeadPipeline", "PipelineOptions", "PipelineResult"]
