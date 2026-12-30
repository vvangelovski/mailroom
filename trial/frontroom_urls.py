from django.contrib import admin
from frontroom.urls import site_patterns

from .inbox_urls import urlpatterns as inbox

urlpatterns = [*inbox, *site_patterns(admin.site)]
