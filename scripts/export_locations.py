import json
from collections import defaultdict
from pathlib import Path

import xlrd


SOURCE_FILE = Path(r"C:\Users\lenovo\Downloads\TalukWiseListDigitisedVillagesKerala.xls")
TARGET_FILE = Path(__file__).resolve().parents[1] / "app" / "data" / "kerala_locations.json"


def main():
    workbook = xlrd.open_workbook(str(SOURCE_FILE))
    sheet = workbook.sheet_by_index(0)

    grouped = defaultdict(lambda: defaultdict(list))
    for row_index in range(2, sheet.nrows):
        _, district, taluk, village = [str(value).strip() for value in sheet.row_values(row_index)]
        if not district or not taluk or not village:
            continue

        district = district.title()
        taluk = taluk.title()
        village = village.title()
        if village not in grouped[district][taluk]:
            grouped[district][taluk].append(village)

    payload = []
    for district in sorted(grouped):
        taluks = []
        for taluk in sorted(grouped[district]):
            taluks.append({"name": taluk, "villages": sorted(grouped[district][taluk])})
        payload.append({"name": district, "taluks": taluks})

    TARGET_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Exported {len(payload)} districts to {TARGET_FILE}")


if __name__ == "__main__":
    main()
