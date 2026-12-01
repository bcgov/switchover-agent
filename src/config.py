import os


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ[name])
    except (KeyError, ValueError):
        return default


config = dict(
    wss_server_host='0.0.0.0',
    wss_server_port=8765,
    active_site='gold',
    passive_site='golddr',
    active_ip='142.34.229.4',
    passive_ip='142.34.64.4',
    py_env=os.environ.get("PY_ENV"),
    switchover_namespace=os.environ.get("KUBE_HEALTH_NAMESPACE"),
    switchover_state_configmap="switchover-state-%s" % os.environ.get(
        "ENVIRONMENT"),
    switchover_state_label_selector="app=switchover,name=switchover-config,env=%s" % os.environ.get(
        "ENVIRONMENT"),
    solution_namespace=os.environ.get("KUBE_NAMESPACE"),
    deployment_health_api="bcgov-health-api-%s-generic-api" % os.environ.get(
        "ENVIRONMENT"),
    deployment_kong_control_plane='konghc-kong',
    deployment_kong_control_plane_label_selector='app.kubernetes.io/instance=konghc',
    deployment_keycloak_maintenance_page='keycloak-maintenance-redirect-generic-api',
    deployment_keycloak_maintenance_page_label_selector='app.kubernetes.io/instance=keycloak-maintenance-redirect',
    keycloak_maintenance_page_deployment='keycloak-maintenance-redirect-generic-api',
    keycloak_maintenance_page_label_selector='app.kubernetes.io/instance=keycloak-maintenance-redirect',
    statefulset_patroni='patroni-spilo',
    statefulset_keycloak='keycloak',
    statefulset_keycloak_label_selector='app.kubernetes.io/instance=keycloak',
    configmap_patroni='patroni-spilo-config',
    configmap_patroni_replicas=3,
    configmap_patroni_env_vars='patroni-spilo-env-vars',
    tekton_label_selector=os.environ.get("TEKTON_LABEL_SELECTOR"),
    tekton_namespace=os.environ.get("KUBE_TEKTON_NAMESPACE"),
    tekton_trigger_url=os.environ.get("TEKTON_URL"),
    tekton_github_ref=os.environ.get("TEKTON_GITHUB_REF"),
    tekton_github_repo=os.environ.get("TEKTON_GITHUB_REPO"),
    tekton_github_hmac_signature=os.environ.get("TEKTON_HMAC_SECRET"),
    tekton_terraform_tfvars=os.environ.get("TERRAFORM_TFVARS"),
    automation_enabled=os.environ.get('AUTOMATION_ENABLED') == 'true',
    patroni_peer_host=os.environ.get("PATRONI_PEER_HOST"),
    patroni_peer_port=os.environ.get("PATRONI_PEER_PORT"),
    kube_health_namespace=os.environ.get("KUBE_HEALTH_NAMESPACE"),
    maintenance_url=os.environ.get("MAINTENANCE_URL"),
    pipeline_retry_interval_seconds=_int_env("PIPELINE_RETRY_INTERVAL_SECONDS", 30),
    pipeline_max_retries=_int_env("PIPELINE_MAX_RETRIES", 2),
    pipeline_retry_total_cap_seconds=_int_env("PIPELINE_RETRY_TOTAL_CAP_SECONDS", 900),
    pipeline_attempt_timeout_seconds=_int_env("PIPELINE_ATTEMPT_TIMEOUT_SECONDS", 360),
    # Worst case from a sustained GSLB change to the logic seeing it is
    # clients.dns.detection_bound_seconds(): 8s with the defaults when
    # lookups fail fast, 15s when every lookup hits the timeout.
    dns_poll_interval_seconds=_int_env("DNS_POLL_INTERVAL_SECONDS", 2),
    dns_confirm_seconds=_int_env("DNS_CONFIRM_SECONDS", 6),
    dns_lookup_timeout_seconds=_int_env("DNS_LOOKUP_TIMEOUT_SECONDS", 3),
)
