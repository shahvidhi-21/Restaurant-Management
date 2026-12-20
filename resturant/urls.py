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

    path('menu/', views.menu_list, name='menu_list'),
    path('menu/add/', views.menu_add, name='menu_add'),
    path('menu/<int:id>/edit/', views.menu_edit, name='menu_edit'),
    path('menu/<int:id>/toggle/', views.menu_toggle_active, name='menu_toggle_active'),
    path('menu/<int:id>/recipe/', views.menu_recipe, name='menu_recipe'),
    path('recipe-lines/<int:id>/update/', views.recipe_line_update, name='recipe_line_update'),
    path('recipe-lines/<int:id>/delete/', views.recipe_line_delete, name='recipe_line_delete'),

    path('orders/', views.order_list, name='order_list'),
    path('orders/new/', views.order_create, name='order_create'),
    path('orders/<int:id>/', views.order_detail, name='order_detail'),
    path('orders/<int:id>/edit/', views.order_edit, name='order_edit'),
    path('orders/<int:id>/items/add/', views.order_add_item, name='order_add_item'),
    path('order-items/<int:id>/update/', views.order_item_update, name='order_item_update'),
    path('order-items/<int:id>/delete/', views.order_item_delete, name='order_item_delete'),
    path('orders/<int:id>/confirm/', views.order_confirm, name='order_confirm'),
    path('orders/<int:id>/complete/', views.order_complete, name='order_complete'),
    path('orders/<int:id>/cancel/', views.order_cancel, name='order_cancel'),
    path('orders/<int:id>/receipt/', views.order_receipt, name='order_receipt'),

    path('ingredients/<int:id>/replenish/', views.ingredient_replenish, name='ingredient_replenish'),
    path('stock-movements/', views.stock_movement_list, name='stock_movement_list'),

    path('reports/sales/', views.sales_report, name='sales_report'),
    path('reports/sales/csv/', views.sales_report_csv, name='sales_report_csv'),
    path('orders/export/', views.order_export_csv, name='order_export_csv'),
]