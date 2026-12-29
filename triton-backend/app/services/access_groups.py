from typing import Any
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from app.core import installation_policy
from app.core.access_control import require_admin
from app.db.entities import AccessGroupEntity, UseCaseEntity
from app.exceptions import ConflictError, ForbiddenError, NotFoundError, UnprocessableEntityError
from app.repositories import access_groups, community_serving
from app.repositories.release_sources import lock_registry
from app.schemas.access_groups import AccessGroupDTO, AccessGroupInstanceOption, AccessGroupRequest, AccessGroupUpdate
from app.services.import_bindings import actor, policy_for
from app.services.serving import admission, instance_grants


def _require_admin(claims: dict[str, Any]) -> None:
    if installation_policy.mode() != "production":
        raise ForbiddenError("Access groups are available only in production mode")
    installation_policy.require("identity_admin")
    require_admin(claims)


def list_groups(session: Session, claims: dict[str, Any]) -> list[AccessGroupDTO]:
    _require_admin(claims)
    cases = {item.group_id: item for item in access_groups.use_cases(session)}
    endpoints = community_serving.targets(session)
    available = admission.serving_options(endpoints).keys()
    result = []
    for group in access_groups.list_all(session):
        case = cases.get(group.id)
        modes = {t.name: case.endpoints[t.identity.hex] for t in endpoints
                 if case and t.catalog == case.name and case.endpoints.get(t.identity.hex) == "team"}
        # Existing team grants are editable through the same instance picker.
        selected = instance_grants.assigned(case) if case else set()
        selected.update(instance_grants.community_id(t) for t in endpoints if t.name in modes)
        result.append(AccessGroupDTO.model_validate(dict(
            id=group.id, name=group.name, revision=group.revision,
            user_ids=access_groups.member_ids(session, group.id),
            instance_ids=access_groups.instance_ids(session, group.id),
            serving_ids=selected & available,
            use_case=case.name if case else None, endpoints=modes,
        )))
    return result


def list_instance_options(
    session: Session, claims: dict[str, Any], include_serving: bool = False,
) -> list[AccessGroupInstanceOption]:
    _require_admin(claims)
    options = [
        AccessGroupInstanceOption(id=instance_id, name=name)
        for instance_id, name in access_groups.list_instance_options(session)
    ]
    if include_serving:
        serving = admission.serving_options(community_serving.targets(session))
        options.extend(AccessGroupInstanceOption(id=key, name=name, catalog=catalog)
                       for key, (name, catalog) in serving.items())
    return options


def _current_group(session: Session, group_id: UUID, revision: int) -> AccessGroupEntity:
    group = access_groups.lock(session, group_id)
    if group is None:
        raise NotFoundError("Access group not found")
    if group.revision != revision:
        raise ConflictError("Access group changed. Reload it before editing.")
    return group


def _save(session: Session, group: AccessGroupEntity, request: AccessGroupRequest) -> AccessGroupDTO:
    if not access_groups.targets_exist(session, request.user_ids, request.instance_ids):
        raise NotFoundError("A selected user or instance no longer exists")
    added_users = request.user_ids - access_groups.member_ids(session, group.id)
    if not request.use_case and added_users and not access_groups.all_viewers(session, added_users):
        raise UnprocessableEntityError("Only viewers can be added to production access groups")
    group.name = request.name
    session.add(group)
    result = AccessGroupDTO(
        id=group.id, name=group.name, revision=group.revision,
        user_ids=request.user_ids, instance_ids=request.instance_ids,
        use_case=request.use_case, endpoints=request.endpoints, serving_ids=request.serving_ids,
    )
    try:
        session.flush()
        access_groups.replace_grants(session, group.id, request.user_ids, request.instance_ids)
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise ConflictError("Group name already exists or a selected user or instance changed") from exc
    return result


def _configure(session: Session, claims: dict[str, Any], group: AccessGroupEntity,
               request: AccessGroupRequest, *, creating: bool = False) -> None:
    case = access_groups.use_case_for_group(session, group.id)
    if not creating and (case.name if case else None) != request.use_case:
        raise ConflictError("A group cannot be moved to another use case.")
    if not request.use_case:
        if request.endpoints or request.serving_ids:
            raise UnprocessableEntityError("Choose a use case for these endpoints.")
        return
    if actor(session, claims)[1] != "admin":
        raise ForbiddenError("Only an administrator can manage use cases.")
    if access_groups.active_members(session, request.user_ids) != request.user_ids:
        raise UnprocessableEntityError("Select active members for this use case.")
    rules = policy_for(session).targets
    grant = rules.get(request.use_case)
    if grant and not request.user_ids.issubset(grant.user_ids):
        raise ForbiddenError("A selected member is outside this use case’s access policy.")
    modes: dict[str, str] = {}
    if request.serving_ids or (case and "serving_ids" not in request.model_fields_set):
        options = admission.serving_options(community_serving.targets(session))
        if case and "serving_ids" not in request.model_fields_set:
            request.serving_ids = instance_grants.assigned(case) & options.keys()
        for key in request.serving_ids:
            if key not in options:
                raise ConflictError("An instance changed. Reload this use case.")
            rule = rules.get(options[key][1])
            if rule and not request.user_ids.issubset(rule.user_ids):
                raise ForbiddenError("A selected member is outside this instance’s access policy.")
            modes[key] = "read"
            # Retain legacy model-access rights only while the same identity remains assigned.
            identity = key.removeprefix("instance:")
            if case and key.startswith("instance:") and case.endpoints.get(identity) == "team":
                modes[identity] = "team"
    for name, mode in sorted(request.endpoints.items()):
        endpoint = community_serving.lock(session, name)
        if not endpoint or endpoint.catalog != request.use_case or endpoint.writer != "community":
            raise ConflictError("The endpoint changed. Reload this use case.")
        modes[endpoint.identity.hex] = mode
    if not case:
        if session.get(UseCaseEntity, request.use_case):
            raise ConflictError("This use case already has a group. Edit it instead.")
        session.add(group)
        try:
            session.flush()
        except IntegrityError as exc:
            session.rollback()
            raise ConflictError("This group name is already in use.") from exc
        case = UseCaseEntity(name=request.use_case, group_id=group.id)
    case.endpoints = modes
    session.add(case)


def create_group(session: Session, claims: dict[str, Any], request: AccessGroupRequest) -> AccessGroupDTO:
    _require_admin(claims)
    lock_registry(session)
    group = AccessGroupEntity(name=request.name)
    _configure(session, claims, group, request, creating=True)
    return _save(session, group, request)


def update_group(
    session: Session, claims: dict[str, Any], group_id: UUID, request: AccessGroupUpdate,
) -> AccessGroupDTO:
    _require_admin(claims)
    lock_registry(session)
    group = _current_group(session, group_id, request.revision)
    _configure(session, claims, group, request)
    group.revision += 1
    return _save(session, group, request)


def delete_group(session: Session, claims: dict[str, Any], group_id: UUID, revision: int) -> None:
    _require_admin(claims)
    group = _current_group(session, group_id, revision)
    case = access_groups.use_case_for_group(session, group_id)
    if case:
        if actor(session, claims)[1] != "admin":
            raise ForbiddenError("Only an administrator can manage use cases.")
        session.delete(case)
        session.flush()
    access_groups.clear_grants(session, group_id)
    session.delete(group)
    session.commit()
