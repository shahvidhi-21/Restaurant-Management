from django.shortcuts import render,redirect
from django.contrib.auth import login,logout
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST
from django.http import HttpResponseForbidden

from django.contrib import messages
from django.core.cache import cache
from django.utils.http import url_has_allowed_host_and_scheme
from .forms import LoginForm

from .models import Ingrident
from .forms import IngridentForm
# Create your views here.
MAX_LOGIN_ATTEMPTS = 5
LOCK_SECONDS = 300  # 5 minutes


def login_user(request):
    if request.user.is_authenticated:
        return redirect('home')
    
    # allows the app to redirect users to the page they originally wanted to visit after successful login
    next_url = request.POST.get('next') or request.GET.get('next', '')

    if request.method == 'POST':
        username = request.POST.get('username', '').strip().lower()
        # IP address helps distinguish login attempts coming from different clients
        ip = request.META.get('REMOTE_ADDR', '')
        key = f'login_fail:{ip}:{username}'
        attempts = cache.get(key, 0)

        if attempts >= MAX_LOGIN_ATTEMPTS:
            messages.error(request, 'Too many failed login attempts. Please try again in 5 minutes.')
            return render(request, 'login.html', {'form': LoginForm(), 'next': next_url})

        form = LoginForm(request, data=request.POST)
        if form.is_valid():
            cache.delete(key)
            # Retrieves the authenticated User object.
            login(request, form.get_user())

            # checks whether the destination URL is allowed.
            if next_url and url_has_allowed_host_and_scheme(
                next_url,
                allowed_hosts={request.get_host()},
                require_https=request.is_secure(),
            ):
                return redirect(next_url)
            return redirect('home')

        cache.set(key, attempts + 1, LOCK_SECONDS)
    else:
        form = LoginForm()

    return render(request, 'login.html', {'form': form, 'next': next_url})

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
def ingredient_edit(request,id):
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
def ingredient_delete(request,id):
    if not request.user.is_superuser:
        return HttpResponseForbidden("You do not have permission to delete ingredients.")
    
    ingredient = Ingrident.objects.get(id=id)
    ingredient.delete()
    return redirect('ingredient_list')