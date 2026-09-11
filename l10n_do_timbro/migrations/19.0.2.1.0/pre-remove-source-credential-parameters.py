"""Remove the obsolete per-company Source credential parameters."""


def migrate(cr, version):
    if not version:
        return
    cr.execute(
        """
        DELETE FROM ir_config_parameter
         WHERE key LIKE 'l10n_do_timbro.company.%.source_credential'
        """
    )
