from django.apps import AppConfig


class AuditConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'audit'
    verbose_name = 'Audit log'

    def ready(self):
        # Connects the model-change receivers (pre_save/post_save/m2m_changed).
        from django.apps import apps
        from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
        from django.db.models.signals import post_delete

        from audit import auth_signals, signals

        # post_delete only for audited models: a global listener would turn off
        # fast-delete for every model in the project.
        for model in apps.get_models():
            if signals.is_audited(model):
                post_delete.connect(
                    signals.capture_delete, sender=model,
                    dispatch_uid=f'audit_post_delete:{model._meta.label_lower}',
                )

        # Session sign-ins (the Django admin). The API's cookie-JWT login
        # records its own events; a failed one also reaches user_login_failed,
        # and both land in the same single per-request event.
        user_logged_in.connect(auth_signals.on_logged_in, dispatch_uid='audit_logged_in')
        user_logged_out.connect(auth_signals.on_logged_out, dispatch_uid='audit_logged_out')
        user_login_failed.connect(auth_signals.on_login_failed, dispatch_uid='audit_login_failed')
