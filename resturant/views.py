from django.shortcuts import render,redirect
from django.contrib.auth import login,logout
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST
from django.http import HttpResponseForbidden

from .models import Ingrident
from .forms import IngridentForm
# Create your views here.
def login_user(request):
    if request.method == 'POST':
        form = AuthenticationForm(request, data=request.POST)
        if form.is_valid():
            user = form.get_user()
            login(request, user)
            return redirect('home')  # Redirect to the home page after successful login
    else:
        form = AuthenticationForm()
    
    return render(request, 'login.html', {'form': form})

@login_required
def home(request):
    return render(request, 'home.html')

@require_POST
def logout_user(request):
    logout(request)
    return redirect('login')  # Redirect to the login page after logout

@login_required
def ingredient_list(request):
    ingredients = Ingrident.objects.all()
    return render(request, 'ingredient_list.html', {'ingredients': ingredients})

@login_required
def ingredient_add(request):
    if not request.user.is_superuser:
        return HttpResponseForbidden("You do not have permission to add ingredients.")
    
    if request.method == 'POST':
        form = IngridentForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect('ingredient_list')
    else:
        form = IngridentForm()
    
    return render(request, 'ingredient_form.html', {'form': form})

@login_required
def ingrident_edit(request,id):
    if not request.user.is_superuser:
        return HttpResponseForbidden("You do not have permission to edit ingredients.")
    
    ingredient = Ingrident.objects.get(id=id)
    
    if request.method == 'POST':
        form = IngridentForm(request.POST, instance=ingredient)
        if form.is_valid():
            form.save()
            return redirect('ingredient_list')
    else:
        form = IngridentForm(instance=ingredient)
    
    return render(request, 'ingredient_form.html', {'form': form, 'ingredient': ingredient})

@login_required
def ingrident_delete(request,id):
    if not request.user.is_superuser:
        return HttpResponseForbidden("You do not have permission to delete ingredients.")
    
    ingredient = Ingrident.objects.get(id=id)
    ingredient.delete()
    return redirect('ingredient_list')