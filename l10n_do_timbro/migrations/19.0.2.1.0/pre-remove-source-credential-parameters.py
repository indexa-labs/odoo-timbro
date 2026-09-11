"""Remove the obsolete per-company Source credential parameters."""


def migrate(cr, version):
    if not version:
        return
    cr.execute(
        """
        DELETE FROM ir_config_parameter
         WHERE key ~ '^l10n_do_timbro[.]company[.][0-9]+[.]source_credential$'
        """
    )
