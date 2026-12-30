from pathlib import Path


def research_fixture(name="valid"):
    path = Path(__file__).parent / "fixtures" / "research" / (name + ".md")
    return path.read_text(encoding="utf-8")
