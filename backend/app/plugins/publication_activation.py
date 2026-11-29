"""Remember the exact publication that passed readiness for each Server owner."""

from app.db import get_engine, repo
from app.plugins.blueprints import approved_packages, catalog
from app.plugins.publication import (
    PublishedRevision,
    ReadyPublication,
    require_restore_grants,
    require_restore_tool_bindings,
)
from app.registry import service
from fastapi import HTTPException
from sqlmodel import Session


def observe_activation(snapshot, *, ready):
    """A late success or failure cannot move a newer binding or another owner's Server."""
    with service.config_write_lock(), Session(get_engine()) as session:
        server = repo.get_server(session, snapshot.id)
        if (
            server is None
            or not server.enabled
            or server.runner != "publication"
            or server.command != snapshot.command
            or server.config_hash != snapshot.config_hash
            or server.owner_generation != snapshot.owner_generation
        ):
            return
        checkpoint = session.get(ReadyPublication, server.id)
        if ready:
            if checkpoint is None:
                checkpoint = ReadyPublication(
                    server_id=server.id,
                    owner_generation=server.owner_generation,
                    revision=server.command,
                )
            if checkpoint.revision != server.command:
                checkpoint.recovery_generation = 0
            checkpoint.revision = server.command
            checkpoint.owner_generation = server.owner_generation
            session.add(checkpoint)
            session.commit()
        elif (
            checkpoint
            and checkpoint.owner_generation == server.owner_generation
            and checkpoint.revision != server.command
        ):
            prior = session.get(PublishedRevision, checkpoint.revision)
            if (
                prior
                and prior.server_id == server.id
                and prior.blueprint == server.source
            ):
                approved = approved_packages(session)
                current = catalog(session, approved).get(prior.blueprint)
                if current is None:
                    return
                try:
                    require_restore_grants(prior, current[0], approved)
                    require_restore_tool_bindings(prior.plan, server)
                except HTTPException:
                    return
                server.command = prior.id
                server.name = prior.title
                server.config_hash = service.compute_hash(server)
                checkpoint.recovery_generation += 1
                session.add(checkpoint)
                repo.save_server(session, server)
