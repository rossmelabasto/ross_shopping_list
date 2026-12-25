from django.contrib.auth.views import LogoutView
from django.urls import path

from web import views

app_name = "web"
HOUSEHOLD = "h/<uuid:household_id>"

urlpatterns = [
    path("", views.home, name="home"),
    path("login", views.LoginView.as_view(), name="login"),
    path("logout", LogoutView.as_view(), name="logout"),
    path("signup", views.signup, name="signup"),
    path("invite/<str:token>", views.invitation, name="invitation"),
    path("settings", views.settings_page, name="settings"),
    path("settings/appearance", views.set_appearance, name="appearance"),
    path("settings/password", views.PasswordView.as_view(), name="password"),
    path("settings/devices/<uuid:token_id>", views.remove_device, name="remove-device"),
    path("households/new", views.new_household, name="new-household"),
    path(HOUSEHOLD, views.board_page, name="board"),
    path(f"{HOUSEHOLD}/items", views.add_item, name="add-item"),
    path(f"{HOUSEHOLD}/items/<uuid:item_id>", views.item_page, name="item"),
    path(f"{HOUSEHOLD}/items/<uuid:item_id>/state", views.set_state, name="set-state"),
    path(f"{HOUSEHOLD}/items/<uuid:item_id>/delete", views.delete_item, name="delete-item"),
    path(f"{HOUSEHOLD}/lists", views.new_list, name="new-list"),
    path(f"{HOUSEHOLD}/lists/<uuid:list_id>", views.list_page, name="list"),
    path(f"{HOUSEHOLD}/lists/<uuid:list_id>/delete", views.delete_list, name="delete-list"),
    path(f"{HOUSEHOLD}/history", views.history, name="history"),
    path(f"{HOUSEHOLD}/people", views.people, name="people"),
    path(f"{HOUSEHOLD}/people/add", views.add_person, name="add-person"),
    path(f"{HOUSEHOLD}/people/invite", views.invite, name="invite"),
    path(f"{HOUSEHOLD}/people/<uuid:member_id>", views.person, name="person"),
    path(f"{HOUSEHOLD}/people/<uuid:member_id>/remove", views.remove_person, name="remove-person"),
    path(f"{HOUSEHOLD}/invitations/<uuid:invitation_id>/revoke", views.revoke, name="revoke"),
]
