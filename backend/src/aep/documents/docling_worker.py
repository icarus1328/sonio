"""Runs inside the separate docling environment, confined, on one file that may be hostile.

Usage: docling_worker.py <input file> <output file> <model folder> <page limit>
It must not import anything from the platform, which is not installed there.
"""

import json
import sys
from pathlib import Path

from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import PdfPipelineOptions, RapidOcrOptions
from docling.document_converter import DocumentConverter, ImageFormatOption, PdfFormatOption


def main() -> None:
    source, target, models, pages = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), int(sys.argv[4])
    options = PdfPipelineOptions(artifacts_path=models, do_ocr=True, do_table_structure=True)
    options.ocr_options = RapidOcrOptions()
    converter = DocumentConverter(
        allowed_formats=[InputFormat.PDF, InputFormat.IMAGE],
        format_options={
            InputFormat.PDF: PdfFormatOption(pipeline_options=options),
            InputFormat.IMAGE: ImageFormatOption(pipeline_options=options),
        },
    )
    result = converter.convert(source, page_range=(1, pages), raises_on_error=True)
    total = getattr(result.input, "page_count", None)
    target.write_text(json.dumps({"markdown": result.document.export_to_markdown(), "pages": total}), "utf-8")


if __name__ == "__main__":
    main()
