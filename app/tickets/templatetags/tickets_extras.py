from django import template

from tickets.render import date_label, time_label

register = template.Library()


@register.filter
def jdate(dt):
    return date_label(dt) if dt else ""


@register.filter
def jtime(dt):
    return time_label(dt) if dt else ""
