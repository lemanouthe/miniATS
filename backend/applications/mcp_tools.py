"""Outils MCP de Mini ATS : mêmes règles que l'API DRF (sérialiseur, filtres, propriétaire)."""

import json
from datetime import date, timedelta
from typing import Annotated, Any, Literal

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db.models import Count, Q
from django.utils import timezone
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from accounts.serializers import UserSerializer
from config.mcp import READ_SCOPE, WRITE_SCOPE, current_user, server

from .filters import ApplicationFilter
from .models import Application
from .serializers import ApplicationSerializer

Status = Literal["to_apply", "applied", "interview", "offer", "rejected"]
Ordering = Literal[
    "-created_at", "created_at", "-applied_at", "applied_at", "company", "-company", "status", "-status"
]
ApplicationId = Annotated[int, Field(description="Identifiant de la candidature", ge=1)]

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
STATUS_HELP = "to_apply (à postuler), applied (postulé), interview (entretien), offer (offre), rejected (refusé)"
MAX_PAGE_SIZE = 50


def _app_url(application_id):
    return f"{settings.PUBLIC_URL}/applications/{application_id}"


def _serialize(application):
    return {**ApplicationSerializer(application).data, "url": _app_url(application.pk)}


def _get(user, application_id):
    application = Application.objects.filter(owner=user, pk=application_id).first()
    if application is None:
        raise ToolError(f"Candidature {application_id} introuvable.")
    return application


def _validation_error(errors):
    details = "; ".join(f"{field} : {' '.join(map(str, messages))}" for field, messages in errors.items())
    return ToolError(f"Données invalides : {details}")


def _save(serializer, **extra):
    if not serializer.is_valid():
        raise _validation_error(serializer.errors)
    return serializer.save(**extra)


def _search(user, query, status=None, applied_after=None, applied_before=None, ordering="-created_at"):
    data = {k: v for k, v in {
        "status": status, "applied_after": applied_after, "applied_before": applied_before,
    }.items() if v is not None}
    filterset = ApplicationFilter(data, queryset=Application.objects.filter(owner=user))
    if not filterset.is_valid():
        raise _validation_error(filterset.errors)
    queryset = filterset.qs
    if query:
        for term in query.split():
            queryset = queryset.filter(
                Q(company__icontains=term) | Q(position__icontains=term) | Q(notes__icontains=term)
            )
    return queryset.order_by(ordering, "-id")


# --- Lecture ------------------------------------------------------------------

@server.tool(
    title="Lister les candidatures",
    description=(
        "Liste les candidatures de l'utilisateur, filtrées et paginées. "
        f"Statuts : {STATUS_HELP}. `search` cherche dans l'entreprise, le poste et les notes."
    ),
    annotations=READ,
)
async def list_applications(
    search: Annotated[str | None, Field(description="Mots à chercher (tous doivent apparaître)")] = None,
    status: Status | None = None,
    applied_after: Annotated[date | None, Field(description="Postulé à partir de cette date (incluse)")] = None,
    applied_before: Annotated[date | None, Field(description="Postulé jusqu'à cette date (incluse)")] = None,
    ordering: Ordering = "-created_at",
    page: Annotated[int, Field(ge=1)] = 1,
    page_size: Annotated[int, Field(ge=1, le=MAX_PAGE_SIZE)] = 20,
) -> dict[str, Any]:
    def run():
        user = current_user(READ_SCOPE)
        queryset = _search(user, search, status, applied_after, applied_before, ordering)
        count = queryset.count()
        start = (page - 1) * page_size
        results = [_serialize(a) for a in queryset[start:start + page_size]]
        return {"count": count, "page": page, "page_size": page_size,
                "has_next": start + page_size < count, "results": results}

    return await sync_to_async(run)()


@server.tool(title="Détail d'une candidature", description="Renvoie une candidature par son identifiant.",
             annotations=READ)
async def get_application(id: ApplicationId) -> dict[str, Any]:
    def run():
        return _serialize(_get(current_user(READ_SCOPE), id))

    return await sync_to_async(run)()


@server.tool(
    title="Bilan des candidatures",
    description="Nombre de candidatures par statut, total, et candidatures ajoutées ces 30 derniers jours.",
    annotations=READ,
)
async def get_stats() -> dict[str, Any]:
    def run():
        user = current_user(READ_SCOPE)
        queryset = Application.objects.filter(owner=user)
        counts = dict(queryset.values_list("status").annotate(n=Count("id")))
        since = timezone.now() - timedelta(days=30)
        return {
            "total": sum(counts.values()),
            "by_status": [
                {"status": value, "label": label, "count": counts.get(value, 0)}
                for value, label in Application.Status.choices
            ],
            "created_last_30_days": queryset.filter(created_at__gte=since).count(),
        }

    return await sync_to_async(run)()


@server.tool(title="Profil", description="Profil de l'utilisateur : nom, poste recherché, ville, présentation…",
             annotations=READ)
async def get_profile() -> dict[str, Any]:
    def run():
        data = dict(UserSerializer(current_user(READ_SCOPE)).data)
        if data.get("avatar"):
            data["avatar"] = settings.PUBLIC_URL + data["avatar"]
        return data

    return await sync_to_async(run)()


# --- Écriture -----------------------------------------------------------------

@server.tool(
    title="Ajouter une candidature",
    description=f"Crée une candidature. Statuts : {STATUS_HELP}.",
    annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False),
)
async def create_application(
    company: Annotated[str, Field(min_length=1, max_length=200, description="Entreprise")],
    position: Annotated[str, Field(min_length=1, max_length=200, description="Intitulé du poste")],
    status: Status = "to_apply",
    job_url: Annotated[str | None, Field(description="Lien de l'offre (URL)")] = None,
    notes: str | None = None,
    applied_at: Annotated[date | None, Field(description="Date de candidature")] = None,
) -> dict[str, Any]:
    def run():
        user = current_user(WRITE_SCOPE)
        data = {"company": company, "position": position, "status": status,
                "job_url": job_url or "", "notes": notes or "", "applied_at": applied_at}
        return _serialize(_save(ApplicationSerializer(data=data), owner=user))

    return await sync_to_async(run)()


@server.tool(
    title="Modifier une candidature",
    description=(
        "Modifie une candidature : seuls les champs fournis changent. "
        f"Statuts : {STATUS_HELP}. `clear_applied_at` efface la date de candidature."
    ),
    annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True,
                                open_world_hint=False),
)
async def update_application(
    id: ApplicationId,
    company: Annotated[str | None, Field(min_length=1, max_length=200)] = None,
    position: Annotated[str | None, Field(min_length=1, max_length=200)] = None,
    status: Status | None = None,
    job_url: Annotated[str | None, Field(description="Lien de l'offre ; chaîne vide pour l'effacer")] = None,
    notes: Annotated[str | None, Field(description="Remplace les notes ; chaîne vide pour les effacer")] = None,
    applied_at: date | None = None,
    clear_applied_at: bool = False,
) -> dict[str, Any]:
    def run():
        application = _get(current_user(WRITE_SCOPE), id)
        data = {k: v for k, v in {
            "company": company, "position": position, "status": status,
            "job_url": job_url, "notes": notes, "applied_at": applied_at,
        }.items() if v is not None}
        if clear_applied_at:
            data["applied_at"] = None
        if not data:
            raise ToolError("Aucun champ à modifier.")
        return _serialize(_save(ApplicationSerializer(application, data=data, partial=True)))

    return await sync_to_async(run)()


@server.tool(
    title="Supprimer une candidature",
    description="Supprime définitivement une candidature. Demander confirmation à l'utilisateur avant.",
    annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True,
                                open_world_hint=False),
)
async def delete_application(id: ApplicationId) -> dict[str, Any]:
    def run():
        application = _get(current_user(WRITE_SCOPE), id)
        label = str(application)
        application.delete()
        return {"deleted": True, "id": id, "application": label}

    return await sync_to_async(run)()


# --- Recherche approfondie de ChatGPT (noms et formats imposés : search, fetch) ---

@server.tool(
    title="Rechercher",
    description="Recherche des candidatures (entreprise, poste, notes). Renvoie id, titre et lien.",
    annotations=READ,
)
async def search(query: str) -> dict[str, Any]:
    def run():
        user = current_user(READ_SCOPE)
        results = [
            {"id": str(a.pk), "title": f"{a.position} · {a.company} ({a.get_status_display()})",
             "url": _app_url(a.pk)}
            for a in _search(user, query)[:MAX_PAGE_SIZE]
        ]
        return {"results": results}

    return await sync_to_async(run)()


@server.tool(title="Lire", description="Contenu complet d'une candidature trouvée par search.", annotations=READ)
async def fetch(id: str) -> dict[str, Any]:
    def run():
        if not id.isdigit():
            raise ToolError(f"Identifiant invalide : {id}")
        data = _serialize(_get(current_user(READ_SCOPE), int(id)))
        return {"id": id, "title": f"{data['position']} · {data['company']}",
                "text": json.dumps(data, ensure_ascii=False, indent=2), "url": data["url"],
                "metadata": {"status": data["status"]}}

    return await sync_to_async(run)()
