"""Explicit, offline-only maintenance. Never imported by the HTTP handler."""
import argparse
import server


def maintain(service, action, project_id=None):
    if not service.config.cloud_mode:
        raise ValueError('Cloud mode required')
    if action == 'schema' and project_id is None:
        return service._init_schema()
    if action != 'af' or not project_id:
        raise ValueError('AF requires one draft project ID')

    def run(connection):
        row = connection.execute(
            "SELECT * FROM projects WHERE id=? FOR UPDATE", (project_id,)
        ).fetchone()
        if not row or row['status'] != 'draft' or row['approved_at'] or row['approved_snapshot']:
            raise ValueError('Expected an unapproved draft')
        profile = connection.execute(
            "SELECT * FROM project_af_profiles WHERE project_id=? FOR UPDATE", (project_id,)
        ).fetchone()
        scope = service._af_scope_public(profile) if profile else None
        if not scope:
            raise ValueError('No stored AF profile')
        now = server.utc_now()
        summary = service._apply_af_defaults(connection, project_id, scope, now)
        service._refresh_af_issue(connection, project_id, scope, summary, now)
    service._write(run)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['schema', 'af'])
    parser.add_argument('--project-id')
    parser.add_argument('--apply', action='store_true', required=True)
    args = parser.parse_args()
    config = server.Config.defaults()
    if not config.cloud_mode or not config.database_url:
        parser.error('Set VERA_DEPLOY_MODE=cloud and DATABASE_URL securely first')
    maintain(server.WorkspaceService(config), args.action, args.project_id)
    print('Maintenance completed:', args.action)
