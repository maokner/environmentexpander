"""Enforce accepted-cohort diversity without counting generated IDs as evidence."""

import math
from collections import Counter

from .diversity import normalized


def signature(row, fields):
    return tuple(normalized(row[field]) for field in fields)


class DiversityPolicy:
    def __init__(self, entity, source_rows, size):
        self.targets = entity.diversity
        self.size = size
        self.count = 0
        self.counts = [Counter() for _ in self.targets]
        self.novel = [0 for _ in self.targets]
        self.baselines = [{signature(row, t.fields) for row in source_rows} for t in self.targets]
        for target in self.targets:
            sampled_together = any(
                group.mode == "sample" and set(target.fields) <= set(group.fields)
                for group in entity.generation_groups
            )
            sampled_together |= (
                len(target.fields) == 1 and entity.generators[target.fields[0]].kind == "sample"
            )
            if size and sampled_together:
                support = {signature(row, target.fields) for row in source_rows}
                cap = math.floor(target.max_share * size + 1e-9)
                if target.min_novel_fraction > 0:
                    raise ValueError(
                        "Seed tuple sampling cannot satisfy a positive novelty target; use model generation"
                    )
                if (
                    target.min_distinct > len(support)
                    or len(support) * cap < size
                    or (target.unique and size > len(support))
                ):
                    raise ValueError(
                        "Seed sample support is too small for the requested diversity targets"
                    )
            if size and target.min_distinct > size:
                raise ValueError(
                    f"Diversity min_distinct exceeds added row count in {entity.table}"
                )
            if size and math.floor(target.max_share * size + 1e-9) < 1:
                raise ValueError(f"Diversity max_share is impossible for {size} added rows")

    def check(self, candidate):
        for index, target in enumerate(self.targets):
            key = signature(candidate, target.fields)
            counts = self.counts[index]
            label = ",".join(target.fields)
            if target.unique and counts[key]:
                raise ValueError(f"Diversity: repeated generated combination in {label}: {key}")
            if counts[key] + 1 > math.floor(target.max_share * self.size + 1e-9):
                raise ValueError(f"Diversity: concentration limit reached for {label}: {key}")
            is_novel = key not in self.baselines[index]
            next_count = self.count + 1
            novel = self.novel[index] + is_novel
            max_novel = novel + self.size - next_count
            if max_novel + 1e-9 < target.min_novel_fraction * self.size:
                raise ValueError(
                    f"Diversity: need more combinations absent from the seed in {label}"
                )
            distinct = len(counts) + (key not in counts)
            if distinct + self.size - next_count < target.min_distinct:
                raise ValueError(
                    f"Diversity: need more distinct combinations in {label}; rejected combination {key} was seen {counts[key]} times; target is {target.min_distinct} distinct among {self.size} added rows"
                )

    def accept(self, candidate):
        for index, target in enumerate(self.targets):
            key = signature(candidate, target.fields)
            self.counts[index][key] += 1
            self.novel[index] += key not in self.baselines[index]
        self.count += 1

    def undo(self, candidate):
        self.count -= 1
        for index, target in enumerate(self.targets):
            key = signature(candidate, target.fields)
            self.counts[index][key] -= 1
            if not self.counts[index][key]:
                del self.counts[index][key]
            self.novel[index] -= key not in self.baselines[index]

    def report(self):
        checks = []
        for index, target in enumerate(self.targets):
            counts = self.counts[index]
            distinct = len(counts)
            share = max(counts.values(), default=0) / self.count if self.count else None
            novelty = self.novel[index] / self.count if self.count else None
            passed = self.count == 0 or (
                distinct >= target.min_distinct
                and novelty + 1e-9 >= target.min_novel_fraction
                and share <= target.max_share + 1e-9
                and (not target.unique or distinct == self.count)
            )
            checks.append(
                {
                    "target": target.model_dump(),
                    "count": self.count,
                    "distinct": distinct,
                    "novel_fraction": novelty,
                    "largest_share": share,
                    "passed": passed,
                }
            )
        return {"passed": all(c["passed"] for c in checks), "checks": checks}
