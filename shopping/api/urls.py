from django.urls import path
from drf_spectacular.views import SpectacularAPIView
from rest_framework.permissions import AllowAny

from shopping.api import views

HOUSEHOLD = "households/<uuid:household_id>"

urlpatterns = [
    path("openapi", SpectacularAPIView.as_view(permission_classes=[AllowAny]), name="openapi"),
    path("me", views.MeView.as_view(), name="me"),
    path("auth/tokens", views.TokensView.as_view(), name="tokens"),
    path("auth/tokens/<uuid:token_id>", views.TokenView.as_view(), name="token"),
    path("invitations/accept", views.InvitationAcceptView.as_view(), name="invitation-accept"),
    path("households", views.HouseholdsView.as_view(), name="households"),
    path(HOUSEHOLD, views.HouseholdDetailView.as_view(), name="household"),
    path(f"{HOUSEHOLD}/members", views.MembersView.as_view(), name="members"),
    path(f"{HOUSEHOLD}/members/<uuid:member_id>", views.MemberView.as_view(), name="member"),
    path(f"{HOUSEHOLD}/invitations", views.InvitationsView.as_view(), name="invitations"),
    path(
        f"{HOUSEHOLD}/invitations/<uuid:invitation_id>",
        views.InvitationView.as_view(),
        name="invitation",
    ),
    path(f"{HOUSEHOLD}/lists", views.ListsView.as_view(), name="lists"),
    path(f"{HOUSEHOLD}/lists/<uuid:list_id>", views.ListDetailView.as_view(), name="list"),
    path(f"{HOUSEHOLD}/items", views.ItemsView.as_view(), name="items"),
    path(f"{HOUSEHOLD}/items/<uuid:item_id>", views.ItemDetailView.as_view(), name="item"),
    path(f"{HOUSEHOLD}/history", views.HistoryView.as_view(), name="history"),
    path(f"{HOUSEHOLD}/sync", views.SyncView.as_view(), name="sync"),
]
