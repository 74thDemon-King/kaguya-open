"""Projects: owner-named groups of approved sources.

A project is created and changed only by explicit owner commands. Its stage
is the owner's own word for where the work is ("drafting", "review"); Kaguya
never infers it. Commitments belong to a project through their source: a
commitment whose ``source_id`` is one of the project's sources is shown with
the project. Nothing here reads a source file.
"""

from __future__ import annotations

from typing import Any, Iterable, List, Optional

from .audit import EventType, Outcome
from .errors import KaguyaError, RecordNotFound
from .models import Project, now_iso
from .permissions import SourcePolicy
from .store import locked


class ProjectError(KaguyaError):
    """A project command was refused."""


def projects_named(text: str, projects: Iterable[Any]) -> List[Any]:
    """Every project whose name equals the written one (spaces around it and letter case
    aside); the caller resolves only when exactly one does. Never a partial or similar name."""
    low = (text or "").strip().lower()
    return [p for p in projects if p.name.strip().lower() == low] if low else []


class ProjectBook:
    def __init__(self, policy: SourcePolicy):
        self.policy = policy
        self.store = policy.store

    def list(self) -> List[Project]:
        return sorted(self.store.projects(), key=lambda p: (p.name.lower(), p.id))

    def get(self, ref: str) -> Project:
        """By id, unique id prefix (4+ characters) or exact name (case-insensitive)."""
        projects = self.store.projects()
        matches = ([p for p in projects if p.id == ref]
                   or [p for p in projects if p.name.lower() == ref.strip().lower()]
                   or [p for p in projects if len(ref) >= 4 and p.id.startswith(ref)])
        if len(matches) != 1:
            raise RecordNotFound(f"No single project matches {ref!r}")
        return matches[0]

    @locked
    def add(self, name: str, source_refs: List[str], stage: Optional[str] = None) -> Project:
        name = name.strip()
        if not name:
            raise ProjectError("A project needs a name")
        if any(p.name.lower() == name.lower() for p in self.store.projects()):
            raise ProjectError(f"A project named {name!r} already exists")
        sources = [self.policy.find(ref) for ref in source_refs]  # approved sources only
        project = Project(name=name, source_ids=sorted({s.id for s in sources}),
                          stage=(stage or "").strip() or None)
        self.store.save_project(project)
        self.store.audit.append(EventType.PROJECT_CREATED, "system", Outcome.SUCCESS,
                                {"id": project.id, "name": name,
                                 "source_ids": project.source_ids, "stage": project.stage})
        return project

    @locked
    def set_stage(self, ref: str, stage: Optional[str]) -> Project:
        project = self.get(ref)
        value = (stage or "").strip() or None
        if value == project.stage:
            raise ProjectError("nothing to change")
        old, project.stage, project.updated_at = project.stage, value, now_iso()
        self.store.save_project(project)
        self.store.audit.append(EventType.PROJECT_CHANGED, "system", Outcome.SUCCESS,
                                {"id": project.id, "field": "stage", "from": old, "to": value})
        return project

    @locked
    def set_sources(self, ref: str, source_refs: List[str]) -> Project:
        project = self.get(ref)
        ids = sorted({self.policy.find(r).id for r in source_refs})
        if ids == project.source_ids:
            raise ProjectError("nothing to change")
        old, project.source_ids, project.updated_at = project.source_ids, ids, now_iso()
        self.store.save_project(project)
        self.store.audit.append(EventType.PROJECT_CHANGED, "system", Outcome.SUCCESS,
                                {"id": project.id, "field": "source_ids", "from": old, "to": ids})
        return project
