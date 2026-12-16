"""Download the models of the document reader, one file at a time. Usage: docling_models.py <folder>

docling's own tool opens several connections at once and fails as a whole if one of them is interrupted.
Only the models for page layout, tables and text recognition are fetched, without the larger ones for formulas and such.
"""

import functools
import sys
from pathlib import Path

import huggingface_hub

huggingface_hub.snapshot_download = functools.partial(huggingface_hub.snapshot_download, max_workers=1)

if __name__ == "__main__":
    from docling.utils.model_downloader import download_models

    download_models(
        output_dir=Path(sys.argv[1]),
        with_layout=True,
        with_tableformer=True,
        with_rapidocr=True,
        with_form_field_classifier=False,
        with_code_formula=False,
        with_picture_classifier=False,
    )
