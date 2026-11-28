"""OPS-26: the pure diagnosis builder — lines out, nothing printed, nothing raised.

`access.diagnose` is handed every fact it reports (state, ingress, egress and the
reason each of them is unknown), so these tests need no store, no ssh and no cloud.
"""

from __future__ import annotations

import shlex

import access
import providers

BASE = {
    "kind": "aws",
    "account": "aws-prod",
    "region": "eu-west-1",
    "provider_id": "i-1",
    "state": "running",
    "state_error": None,
    "ingress": None,
    "ingress_error": None,
    "egress": None,
    "egress_error": None,
}


def _diag(**overrides):
    kwargs = dict(BASE)
    kwargs.update(overrides)
    return access.diagnose(**kwargs)


def _ingress(group_id="sg-123", sources=("198.51.100.0/28",)):
    return providers.Ingress(group_id=group_id, sources=tuple(sources))


# --- the four facts and the verdict ------------------------------------------------

def test_aws_not_allowed_lists_the_state_the_sources_the_address_and_the_fix():
    lines = _diag(ingress=_ingress(), egress="203.0.113.7")

    assert lines == [
        "diagnosis  instance i-1 is running",
        "diagnosis  your address is 203.0.113.7",
        "diagnosis  port 22 is open to: 198.51.100.0/28  (group sg-123)",
        "diagnosis  your address is NOT allowed on port 22",
        "diagnosis  fix (printed, not run): aws --profile aws-prod --region eu-west-1"
        " ec2 authorize-security-group-ingress --group-id sg-123 --protocol tcp"
        " --port 22 --cidr 203.0.113.7/32",
    ]
    assert all(line.startswith("diagnosis  ") for line in lines)


def test_several_sources_are_comma_joined_and_none_says_nothing():
    lines = _diag(ingress=_ingress(sources=("198.51.100.0/28", "192.0.2.0/24")),
                  egress="203.0.113.7")
    assert lines[2] == "diagnosis  port 22 is open to: 198.51.100.0/28, 192.0.2.0/24  (group sg-123)"

    empty = _diag(ingress=_ingress(group_id=None, sources=()), egress="203.0.113.7")
    assert empty[2] == "diagnosis  port 22 is open to: nothing  (group -)"


def test_an_address_inside_a_source_is_allowed_and_prints_no_fix():
    lines = _diag(ingress=_ingress(sources=("203.0.113.0/24",)), egress="203.0.113.7")

    assert lines == [
        "diagnosis  instance i-1 is running",
        "diagnosis  your address is 203.0.113.7",
        "diagnosis  port 22 is open to: 203.0.113.0/24  (group sg-123)",
        "diagnosis  your address is allowed on port 22; the cause is elsewhere"
        " (sshd, key, route, host firewall)",
    ]
    assert not any("authorize" in line for line in lines)


def test_zero_zero_slash_zero_allows_every_address():
    lines = _diag(ingress=_ingress(sources=("0.0.0.0/0",)), egress="198.51.100.99")

    assert lines[-1] == ("diagnosis  your address is allowed on port 22; the cause is"
                         " elsewhere (sshd, key, route, host firewall)")
    assert not any("authorize" in line for line in lines)


def test_an_unparsable_source_is_ignored_and_never_raises():
    allowed = _diag(ingress=_ingress(sources=("not-a-cidr", "203.0.113.0/24")),
                    egress="203.0.113.7")
    assert "allowed on port 22" in allowed[-1] and "NOT allowed" not in allowed[-1]

    refused = _diag(ingress=_ingress(sources=("not-a-cidr",)), egress="203.0.113.7")
    assert refused[3] == "diagnosis  your address is NOT allowed on port 22"
    assert "authorize-security-group-ingress" in refused[4]


def test_no_group_id_says_look_at_the_groups_and_prints_no_command():
    lines = _diag(ingress=_ingress(group_id=None, sources=()), egress="203.0.113.7")

    assert lines[3] == "diagnosis  your address is NOT allowed on port 22"
    assert lines[4] == ("diagnosis  no security group id is known; look at the"
                        " instance's groups in the console")
    assert len(lines) == 5
    assert not any("authorize" in line or "aws " in line for line in lines)


def test_a_stopped_instance_gets_the_not_running_verdict():
    lines = _diag(state="stopped", ingress=_ingress(), egress="203.0.113.7")

    assert lines[0] == "diagnosis  instance i-1 is stopped"
    assert lines[3] == ("diagnosis  the provider reports the instance stopped, not"
                        " running; try: hermes ops sync")


def test_a_running_instance_gets_no_not_running_verdict():
    lines = _diag(state="running", ingress=_ingress(sources=("203.0.113.0/24",)),
                  egress="203.0.113.7")
    assert not any("not running" in line for line in lines)


# --- the unknowns -----------------------------------------------------------------

def test_an_unknown_state_is_reported_and_no_not_running_verdict_is_guessed():
    lines = _diag(state=None, state_error="not found in aws-prod/eu-west-1",
                  ingress=_ingress(), egress="203.0.113.7")

    assert lines[0] == "diagnosis  UNKNOWN describe: not found in aws-prod/eu-west-1"
    assert not any("not running" in line for line in lines)
    assert "authorize-security-group-ingress" in lines[-1]


def test_an_unknown_egress_is_reported_and_no_address_verdict_is_guessed():
    lines = _diag(ingress=_ingress(), egress=None, egress_error="curl exited rc 6")

    assert lines[1] == "diagnosis  UNKNOWN egress: curl exited rc 6"
    assert not any("allowed on port 22" in line for line in lines)
    assert not any("authorize" in line for line in lines)


def test_an_unknown_ingress_is_reported_and_no_verdict_is_guessed():
    lines = _diag(ingress=None, ingress_error="not available yet (OPS-24)",
                  egress="203.0.113.7")

    assert lines[2] == "diagnosis  UNKNOWN ingress_sources: not available yet (OPS-24)"
    assert not any("allowed on port 22" in line for line in lines)
    assert not any("authorize" in line for line in lines)


# --- digitalocean -----------------------------------------------------------------

def test_digitalocean_names_the_firewall_and_never_a_command():
    lines = _diag(kind="digitalocean", provider_id="d-1", account="do-prod",
                  region="sgp1", egress="203.0.113.7")

    assert lines == [
        "diagnosis  instance d-1 is running",
        "diagnosis  your address is 203.0.113.7",
        "diagnosis  DigitalOcean cloud firewalls are not read in v0.2.0; check the"
        " firewall of droplet d-1 for 203.0.113.7/32",
    ]
    assert "aws" not in "\n".join(lines)


def test_digitalocean_without_an_address_says_your_address():
    lines = _diag(kind="digitalocean", provider_id="d-1", egress=None,
                  egress_error="not available yet")

    assert lines[-1] == ("diagnosis  DigitalOcean cloud firewalls are not read in"
                         " v0.2.0; check the firewall of droplet d-1 for your address")
    assert "aws" not in "\n".join(lines)


# --- quoting ----------------------------------------------------------------------

def test_a_hostile_account_name_is_quoted_on_one_safe_line():
    lines = _diag(account="a b;rm", ingress=_ingress(), egress="203.0.113.7")

    fix = [line for line in lines if "fix (printed, not run):" in line]
    assert len(fix) == 1 and "\n" not in fix[0]
    command = fix[0].split("fix (printed, not run): ", 1)[1]
    words = shlex.split(command)
    assert words[:2] == ["aws", "--profile"]
    assert words[2] == "a b;rm"                      # one word once the shell reads it
    assert words[-1] == "203.0.113.7/32"
    assert "--cidr" in words and words[words.index("--port") + 1] == "22"
