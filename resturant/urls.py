from . import views
from django.urls import path

urlpatterns = [
    path('', views.login_user, name='login'),
    path('home/', views.home, name='home'),
    path('logout/', views.logout_user, name='logout'),

    path('ingredients/', views.ingredient_list, name='ingredient_list'),
    path('ingredients/add/', views.ingredient_add, name='ingredient_add'),
    path('ingredients/edit/<int:id>/', views.ingredient_edit, name='ingredient_edit'),
    path('ingredients/delete/<int:id>/', views.ingredient_delete, name='ingredient_delete'),

    path('users/', views.user_list, name='user_list'),
    path('users/add/', views.user_add, name='user_add'),
    path('users/<int:id>/edit/', views.user_edit, name='user_edit'),
    path('users/<int:id>/toggle/', views.user_toggle_active, name='user_toggle_active'),
    path('users/<int:id>/reset-password/', views.user_reset_password, name='user_reset_password'),
    path('change-password/', views.change_password, name='change_password'),
]