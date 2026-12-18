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
]