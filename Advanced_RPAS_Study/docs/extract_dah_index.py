import argparse
import json
import re
from pathlib import Path

from pypdf import PdfReader


def main() -> None:
    parser = argparse.ArgumentParser(description="Build a DAH area-code lookup index")
    parser.add_argument("--pdf", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source-url", required=True)
    parser.add_argument("--effective-date", required=True)
    args = parser.parse_args()

    reader = PdfReader(args.pdf)
    code_re = re.compile(r"\bCY[RADG]\d{2,4}[A-Z]?\b")
    index = {}
    for page_num, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        for match in code_re.finditer(text):
            code = match.group(0)
            if code not in index:
                start = max(0, match.start() - 20)
                end = min(len(text), match.end() + 200)
                index[code] = {
                    "code": code,
                    "firstPage": page_num,
                    "snippet": " ".join(text[start:end].split()),
                }

    if not index:
        raise SystemExit("No DAH area codes found; refusing to write an empty index.")
    meta = {
        "sourceFile": args.pdf.name,
        "sourceUrl": args.source_url,
        "effectiveDate": args.effective_date,
        "pageCount": len(reader.pages),
        "uniqueAreaCodesFound": len(index),
    }
    args.output.write_text(
        json.dumps({"metadata": meta, "areas": index}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(meta, indent=2))


if __name__ == "__main__":
    main()
