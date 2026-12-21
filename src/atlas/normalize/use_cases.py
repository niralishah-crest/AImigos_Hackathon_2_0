"""Map native content items to the controlled use-case taxonomy (config/use_cases.yaml)."""

import re

from atlas.config import Category, UseCaseConfig


def _words(text: str) -> str:
    spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    return re.sub(r"[_\-/.]+", " ", spaced)


class UseCaseClassifier:
    def __init__(self, config: UseCaseConfig):
        self._categories: dict[str, Category] = {entry.id: entry.category for entry in config.taxonomy}
        self._rules = [
            (rule.id, set(rule.content_kinds), re.compile(rule.pattern, re.IGNORECASE))
            for rule in config.rules
        ]
        self._fallback = config.fallback
        unknown = {rule_id for rule_id, _, _ in self._rules} | set(self._fallback.values())
        unknown -= set(self._categories)
        if unknown:
            raise ValueError(f"Taxonomy rules reference unknown ids: {sorted(unknown)}")

    def classify(self, content_kind: str, primary_text: str, secondary_text: str | None = None) -> str:
        for text in (primary_text, secondary_text):
            if not text:
                continue
            words = _words(text)
            for rule_id, kinds, pattern in self._rules:
                if content_kind in kinds and pattern.search(words):
                    return rule_id
        if content_kind not in self._fallback:
            raise KeyError(f"No fallback taxonomy id for content kind: {content_kind}")
        return self._fallback[content_kind]

    def category(self, taxonomy_id: str) -> Category:
        return self._categories[taxonomy_id]
