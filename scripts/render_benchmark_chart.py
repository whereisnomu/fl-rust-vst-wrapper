"""Render the published comparison from the recorded FL render series."""
from pathlib import Path
from statistics import median
import argparse
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "evidence/render-gui-final.xml"
OUTPUT = ROOT / "docs/benchmark.svg"


def render() -> str:
    root = ET.parse(SOURCE).getroot()
    if root.get("comparable") != "True":
        raise ValueError("The render series was not marked comparable")
    values = {}
    for mode in ("native", "rust"):
        rows = root.findall(f"./run[@mode='{mode}']")
        if len(rows) != 3:
            raise ValueError(f"Expected three {mode} runs")
        values[mode] = [median(float(r.get(key)) for r in rows)
                        for key in ("seconds", "wav_write_s")]

    def label(value: float) -> str:
        return f"{value:.2f}".replace(".", ",") + " с"

    def bars(index: int, y: int, maximum: float) -> str:
        result = []
        for i, (mode, name, color) in enumerate((
            ("native", "Штатно", "#70839d"),
            ("rust", "Rust", "#35c6a0"),
        )):
            value = values[mode][index]
            row = y + i * 44
            width = 400 * value / maximum
            result.append(
                f'<text x="30" y="{row + 19}" fill="#dbe5f1">{name}</text>'
                f'<rect x="132" y="{row}" width="{width:.1f}" height="27" rx="5" fill="{color}"/>'
                f'<text x="{142 + width:.1f}" y="{row + 19}" fill="#ffffff">{label(value)}</text>'
            )
        return "\n".join(result)

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="650" height="340" viewBox="0 0 650 340" role="img" aria-labelledby="title desc">
<title id="title">Сравнение времени FL Studio</title>
<desc id="desc">Медианы трёх запусков Kontakt 8. Полный цикл и запись WAV показаны отдельно.</desc>
<rect width="650" height="340" rx="14" fill="#162233"/>
<g font-family="Segoe UI, Arial, sans-serif" font-size="16">
<text x="30" y="35" fill="#ffffff" font-size="21" font-weight="600">FL Studio · Kontakt 8</text>
<text x="30" y="58" fill="#a9bbcf" font-size="13">Медиана трёх запусков на вариант</text>
<text x="30" y="91" fill="#ffffff" font-weight="600">Полный цикл FL</text>
{bars(0, 105, 10)}
<text x="30" y="218" fill="#ffffff" font-weight="600">Запись WAV</text>
{bars(1, 232, 5)}
<text x="30" y="326" fill="#a9bbcf" font-size="12">Шкалы панелей различаются. Кэш ОС не контролировался.</text>
</g></svg>
'''


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    chart = render()
    if args.check:
        if not OUTPUT.exists() or OUTPUT.read_text(encoding="utf-8") != chart:
            raise SystemExit("Benchmark chart is out of date")
        print("Benchmark chart matches the recorded series")
    else:
        OUTPUT.write_text(chart, encoding="utf-8", newline="\n")
