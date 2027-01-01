"""Render pins for the workspace-defaults chart."""

import unittest
from typing import Any, ClassVar

import yaml

from .helpers import (
    DATA_DIR,
    NS_GID,
    SKIP_WITHOUT_HELM,
    USER_GID,
    USER_UID,
    GoldenComparisonTestCase,
    docs_of_kind,
    helm_template,
    workspace_template_docs,
)


@SKIP_WITHOUT_HELM
class TestWorkspaceDefaultsDefaultRender(GoldenComparisonTestCase):
    """Default workspace-defaults render carries exactly the jupyterlab template."""

    rendered: ClassVar[str]
    templates: ClassVar[list[dict[str, Any]]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.rendered = helm_template(
            "charts/workspace-defaults", "workspace-defaults", "values_workspace_defaults_default.yaml"
        )
        cls.templates = workspace_template_docs(cls.rendered)

    def test_single_template_rendered(self) -> None:
        names = [doc["metadata"]["name"] for doc in self.templates]
        self.assertEqual(names, ["jupyterlab"])

    def test_jupyterlab_doc_matches_golden(self) -> None:
        self.compare_to_golden(self.rendered, "golden_workspace_defaults_default.yaml")

    def test_jupyterlab_spec_matches_golden_semantically(self) -> None:
        golden = workspace_template_docs((DATA_DIR / "golden_workspace_defaults_default.yaml").read_text())
        self.assertEqual(len(golden), 1)
        self.assertEqual(golden[0], self.templates[0])

    def test_entry_without_access_strategy_falls_back_to_the_chart_default(self) -> None:
        rendered = helm_template(
            "charts/workspace-defaults",
            "workspace-defaults",
            "values_workspace_defaults_default.yaml",
            set_values=["workspaceTemplates[0].accessStrategy=null"],
        )
        self.assertEqual(workspace_template_docs(rendered)[0], self.templates[0])

    def test_entry_without_env_requirements_renders_none(self) -> None:
        self.assertNotIn("envRequirements", self.templates[0]["spec"])

    def test_entry_env_requirements_render_on_the_template(self) -> None:
        rendered = helm_template(
            "charts/workspace-defaults",
            "workspace-defaults",
            "values_workspace_defaults_default.yaml",
            set_values=[
                "workspaceTemplates[0].envRequirements[0].name=JUPYTER_RTC_ENABLED",
                "workspaceTemplates[0].envRequirements[0].required=true",
                "workspaceTemplates[0].envRequirements[0].regex=^false$",
            ],
        )
        self.assertEqual(
            workspace_template_docs(rendered)[0]["spec"]["envRequirements"],
            [{"name": "JUPYTER_RTC_ENABLED", "required": True, "regex": "^false$"}],
        )


@SKIP_WITHOUT_HELM
class TestWorkspaceDefaultsFixtureEntries(unittest.TestCase):
    """Each fixture renders the entries it lists, and its jupyterlab entry renders the default golden's document.

    The chart renders entries independently, so a drift here is a hand-edited fixture, not a chart change.
    """

    FIXTURES: ClassVar[dict[str, list[str]]] = {
        "values_workspace_defaults_two_templates.yaml": ["jupyterlab", "jupyterlab-gpu"],
        "values_workspace_defaults_custom_pool.yaml": ["jupyterlab", "jupyterlab-gpu-p"],
        "values_workspace_defaults_remote_access.yaml": ["jupyterlab", "vscode", "kirocrew"],
        "values_workspace_defaults_shared.yaml": ["jupyterlab", "jupyterlab-shared"],
    }

    def test_each_fixture_renders_its_entries_with_jupyterlab_unchanged(self) -> None:
        golden = workspace_template_docs((DATA_DIR / "golden_workspace_defaults_default.yaml").read_text())[0]
        for values_file, names in self.FIXTURES.items():
            with self.subTest(values_file=values_file):
                rendered = helm_template("charts/workspace-defaults", "workspace-defaults", values_file)
                templates = workspace_template_docs(rendered)
                self.assertEqual([doc["metadata"]["name"] for doc in templates], names)
                self.assertEqual(next(doc for doc in templates if doc["metadata"]["name"] == "jupyterlab"), golden)


@SKIP_WITHOUT_HELM
class TestWorkspaceDefaultsTemplatePolicies(unittest.TestCase):
    """Every card pins its sharing types and security contexts, whatever the fixture."""

    FIXTURES: ClassVar[list[str]] = [
        "values_workspace_defaults_default.yaml",
        "values_workspace_defaults_two_templates.yaml",
        "values_workspace_defaults_custom_pool.yaml",
        "values_workspace_defaults_multi_ns.yaml",
        "values_workspace_defaults_remote_access.yaml",
        "values_workspace_defaults_shared.yaml",
        "values_workspace_defaults_shared_storage.yaml",
    ]

    def test_every_template_pins_its_sharing_types(self) -> None:
        for values_file in self.FIXTURES:
            for doc in workspace_template_docs(
                helm_template("charts/workspace-defaults", "workspace-defaults", values_file)
            ):
                with self.subTest(values_file=values_file, template=doc["metadata"]["name"]):
                    self.assertIs(doc["spec"]["allowCustomAccessType"], False)
                    self.assertIs(doc["spec"]["allowCustomOwnershipType"], False)

    def test_every_template_locks_both_security_contexts(self) -> None:
        for values_file in self.FIXTURES:
            for doc in workspace_template_docs(
                helm_template("charts/workspace-defaults", "workspace-defaults", values_file)
            ):
                with self.subTest(values_file=values_file, template=doc["metadata"]["name"]):
                    self.assertEqual(doc["spec"]["podSecurityContextOverrides"], {"allow": False})
                    self.assertEqual(doc["spec"]["containerSecurityContextOverrides"], {"allow": False})

    def test_every_template_runs_its_container_as_an_unprivileged_user(self) -> None:
        for values_file in self.FIXTURES:
            for doc in workspace_template_docs(
                helm_template("charts/workspace-defaults", "workspace-defaults", values_file)
            ):
                with self.subTest(values_file=values_file, template=doc["metadata"]["name"]):
                    context = doc["spec"]["defaultContainerSecurityContext"]
                    self.assertIs(context["runAsNonRoot"], True)
                    self.assertNotEqual(doc["spec"]["defaultPodSecurityContext"]["runAsUser"], 0)
                    self.assertIs(context["allowPrivilegeEscalation"], False)
                    self.assertEqual(context["capabilities"], {"drop": ["ALL"]})

    def test_every_template_hardens_the_pod_for_identity_templates(self) -> None:
        # The operator rejects a template with identity templates unless the pod sets both.
        for values_file in self.FIXTURES:
            for doc in workspace_template_docs(
                helm_template("charts/workspace-defaults", "workspace-defaults", values_file)
            ):
                with self.subTest(values_file=values_file, template=doc["metadata"]["name"]):
                    context = doc["spec"]["defaultPodSecurityContext"]
                    self.assertIs(context["runAsNonRoot"], True)
                    self.assertEqual(context["supplementalGroupsPolicy"], "Strict")

    def test_every_template_keeps_its_pods_off_privileged_ports(self) -> None:
        # Lustre file servers only admit clients whose source port is below 1024.
        for values_file in self.FIXTURES:
            for doc in workspace_template_docs(
                helm_template("charts/workspace-defaults", "workspace-defaults", values_file)
            ):
                with self.subTest(values_file=values_file, template=doc["metadata"]["name"]):
                    self.assertIn(
                        {"name": "net.ipv4.ip_unprivileged_port_start", "value": "1024"},
                        doc["spec"]["defaultPodSecurityContext"]["sysctls"],
                    )

    def test_every_template_runs_private_cards_as_the_owner_and_shared_ones_as_the_namespace(self) -> None:
        for values_file in self.FIXTURES:
            for doc in workspace_template_docs(
                helm_template("charts/workspace-defaults", "workspace-defaults", values_file)
            ):
                with self.subTest(values_file=values_file, template=doc["metadata"]["name"]):
                    spec = doc["spec"]
                    container, pod = spec["defaultContainerSecurityContext"], spec["defaultPodSecurityContext"]
                    # On the pod, so the init container runs as the same identity.
                    self.assertNotIn("runAsUser", container)
                    self.assertNotIn("runAsGroup", container)
                    if spec["defaultAccessType"] == "Public":
                        self.assertEqual((pod["runAsUser"], pod["runAsGroup"]), (NS_GID, NS_GID))
                        self.assertEqual(pod["fsGroup"], NS_GID)
                        self.assertNotIn("supplementalGroups", pod)
                    else:
                        self.assertEqual((pod["runAsUser"], pod["runAsGroup"]), (USER_UID, USER_GID))
                        self.assertEqual(pod["fsGroup"], USER_GID)
                        self.assertEqual(pod["supplementalGroups"], [NS_GID])

    def test_every_template_refuses_extra_volumes_and_init_containers(self) -> None:
        for values_file in self.FIXTURES:
            for doc in workspace_template_docs(
                helm_template("charts/workspace-defaults", "workspace-defaults", values_file)
            ):
                with self.subTest(values_file=values_file, template=doc["metadata"]["name"]):
                    self.assertIs(doc["spec"]["allowSecondaryStorages"], False)
                    self.assertIs(doc["spec"]["allowCustomInitContainers"], False)


@SKIP_WITHOUT_HELM
class TestWorkspaceDefaultsSharedCardRender(unittest.TestCase):
    """The built-in jupyterlab-shared card is the jupyterlab card pinned Public."""

    templates: ClassVar[dict[str, dict[str, Any]]]

    @classmethod
    def setUpClass(cls) -> None:
        rendered = helm_template(
            "charts/workspace-defaults", "workspace-defaults", "values_workspace_defaults_shared.yaml"
        )
        cls.templates = {doc["metadata"]["name"]: doc for doc in workspace_template_docs(rendered)}

    def test_shared_card_pins_public(self) -> None:
        spec = self.templates["jupyterlab-shared"]["spec"]
        self.assertEqual((spec["defaultAccessType"], spec["defaultOwnershipType"]), ("Public", "Public"))

    def test_jupyterlab_card_pins_owner_only(self) -> None:
        spec = self.templates["jupyterlab"]["spec"]
        self.assertEqual((spec["defaultAccessType"], spec["defaultOwnershipType"]), ("OwnerOnly", "OwnerOnly"))

    def test_shared_card_is_not_the_default(self) -> None:
        labels = self.templates["jupyterlab-shared"]["metadata"]["labels"]
        self.assertEqual(labels["workspace.jupyter.org/default-template"], "false")

    def test_shared_card_differs_from_jupyterlab_in_sharing_and_copy_only(self) -> None:
        shared, private = self.templates["jupyterlab-shared"]["spec"], self.templates["jupyterlab"]["spec"]
        differing = {key for key in shared.keys() | private.keys() if shared.get(key) != private.get(key)}
        self.assertEqual(
            differing,
            {
                "displayName",
                "description",
                "defaultAccessType",
                "defaultOwnershipType",
                "defaultPodSecurityContext",
            },
        )


@SKIP_WITHOUT_HELM
class TestWorkspaceDefaultsAdmissionPolicyRender(unittest.TestCase):
    """The admission policy keeps workspaces on their card in the workspace namespaces, and lets admins move them."""

    docs: ClassVar[dict[str, dict[str, Any]]]

    @classmethod
    def setUpClass(cls) -> None:
        rendered = helm_template(
            "charts/workspace-defaults", "workspace-defaults", "values_workspace_defaults_default.yaml"
        )
        cls.docs = {d["kind"]: d for d in yaml.safe_load_all(rendered) if d}

    def test_binding_denies_in_the_workspace_namespaces(self) -> None:
        binding = self.docs["ValidatingAdmissionPolicyBinding"]["spec"]
        self.assertEqual(binding["policyName"], self.docs["ValidatingAdmissionPolicy"]["metadata"]["name"])
        self.assertEqual(binding["validationActions"], ["Deny"])
        self.assertEqual(
            binding["matchResources"]["namespaceSelector"]["matchLabels"],
            {"workspace.jupyter.org/workspaces-enabled": "true"},
        )

    def test_policy_fails_closed_on_workspace_updates(self) -> None:
        spec = self.docs["ValidatingAdmissionPolicy"]["spec"]
        self.assertEqual(spec["failurePolicy"], "Fail")
        rule = spec["matchConstraints"]["resourceRules"][0]
        self.assertEqual((rule["resources"], rule["operations"]), (["workspaces"], ["UPDATE"]))

    def test_policy_holds_the_template_ref(self) -> None:
        [validation] = self.docs["ValidatingAdmissionPolicy"]["spec"]["validations"]
        self.assertIn("object.spec.templateRef.name == oldObject.spec.templateRef.name", validation["expression"])
        self.assertIn("variables.newTemplateNamespace == variables.oldTemplateNamespace", validation["expression"])

    def test_admin_group_is_exempt_from_the_card_move_rule(self) -> None:
        expressions = [v["expression"] for v in self.docs["ValidatingAdmissionPolicy"]["spec"]["validations"]]
        self.assertTrue(any('"cluster-workspace-admin" in request.userInfo.groups' in e for e in expressions))


@SKIP_WITHOUT_HELM
class TestWorkspaceDefaultsSharedStorageRender(unittest.TestCase):
    """With two EFS volumes, each namespace gets a static claim per volume its cards mount, locked."""

    rendered: ClassVar[list[dict[str, Any]]]
    templates: ClassVar[dict[str, dict[str, Any]]]

    @classmethod
    def setUpClass(cls) -> None:
        rendered = helm_template(
            "charts/workspace-defaults", "workspace-defaults", "values_workspace_defaults_shared_storage.yaml"
        )
        cls.rendered = [doc for doc in yaml.safe_load_all(rendered) if doc]
        cls.templates = {doc["metadata"]["name"]: doc for doc in workspace_template_docs(rendered)}

    def _of_kind(self, kind: str) -> dict[str, dict[str, Any]]:
        return {
            f"{d['metadata'].get('namespace', '')}/{d['metadata']['name']}": d
            for d in self.rendered
            if d["kind"] == kind
        }

    def test_each_namespace_gets_a_claim_per_volume(self) -> None:
        self.assertEqual(
            set(self._of_kind("PersistentVolumeClaim")),
            {
                "default/efs-home",
                "default/efs-team",
                "team-a/efs-home",
                "team-a/efs-team",
                "team-a/s3files-results",
                "team-a/fsx-scratch",
                "team-a/s3own-models",
            },
        )

    def test_each_volume_is_reserved_for_its_claim(self) -> None:
        for name, pv in self._of_kind("PersistentVolume").items():
            with self.subTest(pv=name):
                ref = pv["spec"]["claimRef"]
                claim = self._of_kind("PersistentVolumeClaim")[f"{ref['namespace']}/{ref['name']}"]
                self.assertEqual(claim["spec"]["volumeName"], pv["metadata"]["name"])
                self.assertEqual(claim["spec"]["storageClassName"], "")
                self.assertEqual(pv["spec"]["storageClassName"], "")

    def test_volume_names_join_claim_and_namespace_with_a_dot(self) -> None:
        # A dash would let "efs-home" in "team-ml" and "efs-home-team" in "ml" collide.
        self.assertEqual(
            {pv["metadata"]["name"] for pv in self._of_kind("PersistentVolume").values()},
            {
                "efs-home.default",
                "efs-team.default",
                "efs-home.team-a",
                "efs-team.team-a",
                "s3files-results.team-a",
                "fsx-scratch.team-a",
                "s3own-models.team-a",
            },
        )

    def test_volumes_keep_the_files(self) -> None:
        for name, pv in self._of_kind("PersistentVolume").items():
            with self.subTest(pv=name):
                self.assertEqual(pv["spec"]["persistentVolumeReclaimPolicy"], "Retain")

    def test_efs_volumes_mount_with_iam(self) -> None:
        for name, pv in self._of_kind("PersistentVolume").items():
            if name.startswith("/efs-"):
                with self.subTest(pv=name):
                    self.assertEqual(pv["spec"]["mountOptions"], ["iam"])

    def test_s3files_volume_mounts_through_the_efs_driver_without_options(self) -> None:
        pv = self._of_kind("PersistentVolume")["/s3files-results.team-a"]
        self.assertEqual(
            pv["spec"]["csi"],
            {"driver": "efs.csi.aws.com", "volumeHandle": "s3files:fs-0abcdef0123456789::fsap-0000000000000000s"},
        )
        self.assertNotIn("mountOptions", pv["spec"])

    def test_fsx_volume_mounts_the_namespace_directory(self) -> None:
        pv = self._of_kind("PersistentVolume")["/fsx-scratch.team-a"]
        self.assertEqual(pv["spec"]["csi"]["driver"], "fsx.csi.aws.com")
        self.assertEqual(pv["spec"]["csi"]["volumeAttributes"]["mountname"], "abcdefgh/namespaces.scratch/1500000000")
        self.assertEqual(pv["spec"]["mountOptions"], ["flock"])

    def test_s3_volume_mounts_read_only_as_the_namespace_group(self) -> None:
        pv = self._of_kind("PersistentVolume")["/s3own-models.team-a"]
        self.assertEqual(pv["spec"]["csi"]["driver"], "s3.csi.aws.com")
        self.assertTrue(pv["spec"]["csi"]["readOnly"])
        self.assertEqual(pv["spec"]["csi"]["volumeAttributes"]["authenticationSource"], "driver")
        options = pv["spec"]["mountOptions"]
        for option in ("read-only", "uid=1343225856", "gid=1500000000", "file-mode=0440", "dir-mode=0550"):
            with self.subTest(option=option):
                self.assertIn(option, options)
        self.assertIn("prefix models/", options)

    def test_private_card_mounts_the_s3_volume_read_only(self) -> None:
        volumes = {v["name"]: v for v in self.templates["jupyterlab"]["spec"]["defaultVolumes"]}
        self.assertTrue(volumes["s3own-models"]["readOnly"])
        self.assertNotIn("readOnly", volumes["efs-team"])

    def test_volumes_carry_the_sharing_mode_the_guard_reads(self) -> None:
        labels = {
            f"{pv['spec']['claimRef']['namespace']}/{pv['spec']['claimRef']['name']}": pv["metadata"]["labels"]
            for pv in self._of_kind("PersistentVolume").values()
        }
        for key, sharing in (("default/efs-home", "user"), ("team-a/efs-team", "namespace")):
            with self.subTest(claim=key):
                self.assertEqual(labels[key]["workspace.jupyter.org/shared-storage-sharing"], sharing)
                self.assertEqual(labels[key]["workspace.jupyter.org/shared-storage"], key.split("/")[1])

    def test_namespaces_share_the_user_volume_access_point_but_not_their_own(self) -> None:
        handles = {
            f"{pv['spec']['claimRef']['namespace']}/{pv['spec']['claimRef']['name']}": pv["spec"]["csi"]["volumeHandle"]
            for pv in self._of_kind("PersistentVolume").values()
        }
        fs = "fs-0123456789abcdef0"
        self.assertEqual(handles["default/efs-home"], f"{fs}::fsap-0000000000000000u")
        self.assertEqual(handles["team-a/efs-home"], f"{fs}::fsap-0000000000000000u")
        self.assertEqual(handles["default/efs-team"], f"{fs}::fsap-0000000000000000d")
        self.assertEqual(handles["team-a/efs-team"], f"{fs}::fsap-0000000000000000a")

    def test_private_card_mounts_both_directories_locked(self) -> None:
        spec = self.templates["jupyterlab"]["spec"]
        self.assertEqual(
            [v["persistentVolumeClaimName"] for v in spec["defaultVolumes"]], ["efs-home", "efs-team", "s3own-models"]
        )
        self.assertEqual(spec["volumeOverrides"], {"allow": False})

    def test_private_card_mounts_the_owners_directory_of_the_user_volume_only(self) -> None:
        volumes = {v["name"]: v for v in self.templates["jupyterlab"]["spec"]["defaultVolumes"]}
        self.assertEqual(volumes["efs-home"]["subPath"], "{{ .User.Uid }}")
        self.assertEqual(volumes["efs-home"]["mountPath"], "/home/jovyan/private")
        self.assertNotIn("subPath", volumes["efs-team"])

    def test_init_container_alone_mounts_the_user_volume_root(self) -> None:
        spec = self.templates["jupyterlab"]["spec"]
        (init,) = spec["defaultInitContainers"]
        self.assertEqual(init["image"], spec["defaultImage"])
        self.assertEqual(init["volumeMounts"], [{"name": "efs-home", "mountPath": "/mnt/user-volumes/efs-home"}])
        self.assertNotIn("subPath", init["volumeMounts"][0])
        self.assertEqual(init["command"][:2], ["/bin/bash", "-c"])
        self.assertEqual(init["command"][-1], "/mnt/user-volumes")
        self.assertIn('mkdir -m 0700 "$dir"', init["command"][2])
        # No identity of its own: it runs as the owner, through the pod security context.
        self.assertEqual(
            init["securityContext"],
            {
                "runAsNonRoot": True,
                "allowPrivilegeEscalation": False,
                "readOnlyRootFilesystem": True,
                "capabilities": {"drop": ["ALL"]},
            },
        )

    def test_shared_card_mounts_the_namespace_directory_only(self) -> None:
        spec = self.templates["jupyterlab-shared"]["spec"]
        self.assertEqual([v["persistentVolumeClaimName"] for v in spec["defaultVolumes"]], ["efs-team"])
        self.assertEqual(spec["volumeOverrides"], {"allow": False})
        self.assertNotIn("defaultInitContainers", spec)

    def test_no_claim_without_shared_storage(self) -> None:
        rendered = helm_template(
            "charts/workspace-defaults", "workspace-defaults", "values_workspace_defaults_shared.yaml"
        )
        kinds = {doc["kind"] for doc in yaml.safe_load_all(rendered) if doc}
        self.assertFalse(kinds & {"PersistentVolume", "PersistentVolumeClaim"})
        for doc in workspace_template_docs(rendered):
            self.assertNotIn("defaultVolumes", doc["spec"])


@SKIP_WITHOUT_HELM
class TestWorkspaceDefaultsTwoTemplateRender(unittest.TestCase):
    """The jupyterlab-gpu entry renders a fenced fixed-shape template beside jupyterlab."""

    templates: ClassVar[list[dict[str, Any]]]
    gpu: ClassVar[dict[str, Any]]

    @classmethod
    def setUpClass(cls) -> None:
        rendered = helm_template(
            "charts/workspace-defaults", "workspace-defaults", "values_workspace_defaults_two_templates.yaml"
        )
        cls.templates = workspace_template_docs(rendered)
        cls.gpu = next(doc for doc in cls.templates if doc["metadata"]["name"] == "jupyterlab-gpu")

    def test_gpu_template_bounds_pinned(self) -> None:
        bounds = self.gpu["spec"]["resourceBounds"]["resources"]
        self.assertEqual(bounds["cpu"], {"min": "3", "max": "3"})
        self.assertEqual(bounds["memory"], {"min": "12Gi", "max": "12Gi"})
        self.assertEqual(bounds["nvidia.com/gpu"], {"min": "1", "max": "1"})

    def test_gpu_template_default_resources_match_bounds(self) -> None:
        pinned = {"cpu": "3", "memory": "12Gi", "nvidia.com/gpu": "1"}
        resources = self.gpu["spec"]["defaultResources"]
        self.assertEqual(resources["requests"], pinned)
        self.assertEqual(resources["limits"], pinned)

    def test_gpu_template_placement(self) -> None:
        spec = self.gpu["spec"]
        self.assertEqual(spec["defaultNodeSelector"], {"jupyter-deploy/role": "workspaces-gpu"})
        self.assertEqual(
            spec["defaultTolerations"],
            [{"key": "jupyter-deploy/role", "operator": "Equal", "value": "workspaces-gpu", "effect": "NoSchedule"}],
        )

    def test_gpu_template_idle_timeout(self) -> None:
        self.assertEqual(self.gpu["spec"]["defaultIdleShutdown"]["idleTimeoutInMinutes"], 60)
        overrides = self.gpu["spec"]["idleShutdownOverrides"]
        self.assertEqual(overrides["minIdleTimeoutInMinutes"], 15)
        self.assertEqual(overrides["maxIdleTimeoutInMinutes"], 480)

    def test_gpu_template_not_default(self) -> None:
        self.assertEqual(self.gpu["metadata"]["labels"]["workspace.jupyter.org/default-template"], "false")


@SKIP_WITHOUT_HELM
class TestWorkspaceDefaultsCustomPoolRender(unittest.TestCase):
    """A hand-written GPU pool entry renders its own template fenced to its role."""

    templates: ClassVar[list[dict[str, Any]]]
    custom: ClassVar[dict[str, Any]]

    @classmethod
    def setUpClass(cls) -> None:
        rendered = helm_template(
            "charts/workspace-defaults", "workspace-defaults", "values_workspace_defaults_custom_pool.yaml"
        )
        cls.templates = workspace_template_docs(rendered)
        cls.custom = next(doc for doc in cls.templates if doc["metadata"]["name"] == "jupyterlab-gpu-p")

    def test_placement_follows_entry_role(self) -> None:
        spec = self.custom["spec"]
        self.assertEqual(spec["defaultNodeSelector"], {"jupyter-deploy/role": "workspaces-gpu-p"})
        self.assertEqual(
            spec["defaultTolerations"],
            [
                {
                    "key": "jupyter-deploy/role",
                    "operator": "Equal",
                    "value": "workspaces-gpu-p",
                    "effect": "NoSchedule",
                }
            ],
        )

    def test_bounds_pinned_from_entry(self) -> None:
        bounds = self.custom["spec"]["resourceBounds"]["resources"]
        self.assertEqual(bounds["cpu"], {"min": "7500m", "max": "7500m"})
        self.assertEqual(bounds["memory"], {"min": "55Gi", "max": "55Gi"})
        self.assertEqual(bounds["nvidia.com/gpu"], {"min": "1", "max": "1"})

    def test_idle_timeout_from_entry(self) -> None:
        self.assertEqual(self.custom["spec"]["defaultIdleShutdown"]["idleTimeoutInMinutes"], 20)


@SKIP_WITHOUT_HELM
class TestWorkspaceDefaultsMultiNamespaceRender(unittest.TestCase):
    """Templates land in the namespace of their entry; every workspace namespace gets a NetworkPolicy."""

    rendered: ClassVar[str]

    @classmethod
    def setUpClass(cls) -> None:
        cls.rendered = helm_template(
            "charts/workspace-defaults", "workspace-defaults", "values_workspace_defaults_multi_ns.yaml"
        )

    def test_templates_placed_per_namespace(self) -> None:
        placed = sorted(
            f"{d['metadata']['namespace']}/{d['metadata']['name']}" for d in workspace_template_docs(self.rendered)
        )
        self.assertEqual(placed, ["team-a/jupyterlab", "team-a/jupyterlab-small", "team-b/jupyterlab"])

    def test_access_strategy_stays_shared(self) -> None:
        for doc in workspace_template_docs(self.rendered):
            self.assertEqual(
                doc["spec"]["defaultAccessStrategy"],
                {"name": "oauth-access-strategy", "namespace": "jupyter-k8s-shared"},
            )

    def test_network_policy_per_namespace(self) -> None:
        namespaces = [d["metadata"]["namespace"] for d in docs_of_kind(self.rendered, "NetworkPolicy")]
        self.assertEqual(namespaces, ["team-a", "team-b"])


@SKIP_WITHOUT_HELM
class TestWorkspaceDefaultsRemoteAccessRender(unittest.TestCase):
    """With remote access on, the vscode and kirocrew cards render beside jupyterlab and the router may reach the
    sidecar port."""

    rendered: ClassVar[str]
    templates: ClassVar[list[dict[str, Any]]]
    vscode: ClassVar[dict[str, Any]]
    kirocrew: ClassVar[dict[str, Any]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.rendered = helm_template(
            "charts/workspace-defaults", "workspace-defaults", "values_workspace_defaults_remote_access.yaml"
        )
        cls.templates = workspace_template_docs(cls.rendered)
        cls.vscode = next(doc for doc in cls.templates if doc["metadata"]["name"] == "vscode")
        cls.kirocrew = next(doc for doc in cls.templates if doc["metadata"]["name"] == "kirocrew")

    def test_vscode_template_references_the_websocket_strategy(self) -> None:
        self.assertEqual(
            self.vscode["spec"]["defaultAccessStrategy"],
            {"name": "websocket-access-strategy", "namespace": "jupyter-k8s-shared"},
        )

    def test_vscode_readiness_probe_connects_to_the_loopback_ssh_port_from_inside(self) -> None:
        """The SSH server binds loopback, which a TCP probe from the node cannot reach."""
        self.assertEqual(
            self.vscode["spec"]["defaultReadinessProbe"],
            {
                "exec": {"command": ["bash", "-c", "exec 3<>/dev/tcp/127.0.0.1/2222"]},
                "initialDelaySeconds": 2,
                "periodSeconds": 3,
                "failureThreshold": 30,
            },
        )

    def test_vscode_template_carries_no_idle_policy(self) -> None:
        self.assertNotIn("defaultIdleShutdown", self.vscode["spec"])
        self.assertNotIn("idleShutdownOverrides", self.vscode["spec"])

    def test_vscode_template_starts_the_image_with_its_entrypoint(self) -> None:
        self.assertNotIn("defaultContainerConfig", self.vscode["spec"])

    def test_kirocrew_template_starts_the_vscode_image_with_its_own_command(self) -> None:
        self.assertEqual(self.kirocrew["spec"]["defaultImage"], self.vscode["spec"]["defaultImage"])
        self.assertEqual(
            self.kirocrew["spec"]["defaultContainerConfig"],
            {
                "command": [
                    "/usr/bin/tini",
                    "--",
                    "/usr/local/bin/workspace-entrypoint.sh",
                    "/usr/local/bin/kirocrew-start.py",
                    "/usr/local/bin/remote-access-server",
                    "--port",
                    "2222",
                ]
            },
        )

    def test_kirocrew_template_differs_from_vscode_in_command_sizes_and_copy_only(self) -> None:
        """The gateway is reached through the SSH connection: no port, strategy or probe of its own."""
        differing = {
            key
            for key in self.kirocrew["spec"].keys() | self.vscode["spec"].keys()
            if self.kirocrew["spec"].get(key) != self.vscode["spec"].get(key)
        }
        self.assertEqual(
            differing,
            {
                "appType",
                "displayName",
                "description",
                "defaultContainerConfig",
                "defaultResources",
                "resourceBounds",
                "primaryStorage",
            },
        )

    def test_a_card_sets_the_smallest_home_volume_or_leaves_it_at_the_charts_one(self) -> None:
        """Kiro Crew installs onto the home volume, which a workspace may not ask to be smaller than that needs."""
        self.assertEqual(self.kirocrew["spec"]["primaryStorage"]["minSize"], "5Gi")
        self.assertEqual(self.vscode["spec"]["primaryStorage"]["minSize"], "1Gi")
        self.assertEqual(
            {key: value for key, value in self.kirocrew["spec"]["primaryStorage"].items() if key != "minSize"},
            {key: value for key, value in self.vscode["spec"]["primaryStorage"].items() if key != "minSize"},
        )

    def test_network_policy_admits_the_sidecar_port_from_the_traefik_pods_only(self) -> None:
        policies = [
            p for p in docs_of_kind(self.rendered, "NetworkPolicy") if p["metadata"]["name"] == "workspace-ingress"
        ]
        self.assertEqual([p["metadata"]["namespace"] for p in policies], ["default"])
        self.assertEqual(
            policies[0]["spec"]["ingress"],
            [
                {
                    "from": [
                        {
                            "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "jupyter-k8s-router"}},
                            "podSelector": {"matchLabels": {"app": "traefik", "component": "router"}},
                        }
                    ],
                    "ports": [{"port": 8888, "protocol": "TCP"}, {"port": 8080, "protocol": "TCP"}],
                },
                {
                    "from": [
                        {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "jupyter-k8s-system"}}}
                    ],
                    "ports": [{"port": 8888, "protocol": "TCP"}],
                },
            ],
        )


@SKIP_WITHOUT_HELM
class TestWorkspaceDefaultsNetworkPolicyGuards(unittest.TestCase):
    """A rule without ports admits every port and an empty podSelector every pod, so the chart refuses both."""

    def _render_refused_with(self, set_value: str, message: str) -> None:
        with self.assertRaises(AssertionError) as refused:
            helm_template(
                "charts/workspace-defaults",
                "workspace-defaults",
                "values_workspace_defaults_default.yaml",
                set_values=[set_value],
            )
        self.assertIn(message, str(refused.exception))

    def test_empty_router_ports_refused(self) -> None:
        self._render_refused_with(
            "networkPolicy.routerPorts=null", "networkPolicy.routerPorts must list at least one port"
        )

    def test_empty_operator_ports_refused(self) -> None:
        self._render_refused_with(
            "networkPolicy.operatorPorts=null", "networkPolicy.operatorPorts must list at least one port"
        )

    def test_legacy_single_port_key_refused(self) -> None:
        self._render_refused_with("networkPolicy.port=8888", "networkPolicy.port was replaced")

    def test_empty_router_pod_labels_refused(self) -> None:
        self._render_refused_with(
            "networkPolicy.routerPodLabels=null", "networkPolicy.routerPodLabels must name the router pods"
        )

    def test_non_map_router_pod_labels_refused(self) -> None:
        self._render_refused_with(
            "networkPolicy.routerPodLabels=traefik", "networkPolicy.routerPodLabels must name the router pods"
        )
