import pytest

from exhibition_assistant.auth.identity import Access, access_from_groups


def test_venues_and_tools_come_from_group_paths() -> None:
    access = access_from_groups(
        ["/venues/C", "/tools/get_transport", "/venues/A", "/tools/get_exhibit", "/venues/A"]
    )

    assert access == Access(venues=("A", "C"), tools=("get_exhibit", "get_transport"))


def test_the_admin_role_comes_from_its_group_alone() -> None:
    # The metrics page needs it (ADR-0020); it grants no venue and no tool.
    assert access_from_groups(["/roles/admin", "/roles/admin"]) == Access(
        venues=(), tools=(), roles=("admin",)
    )


@pytest.mark.parametrize(
    "group",
    [
        "/venues/",
        "/venues/a",
        "/venues/A/rooms",
        "/venues/A ",
        "/venues/" + "A" * 17,
        "venues/A",
        "/Venues/A",
        "/admins",
        "/tools/send_email",
        "/tools/",
        "/tools/get_exhibit/extra",
        "/roles/",
        "/roles/Admin",
        "/roles/superuser",
        "/roles/admin/extra",
        "/admin",
    ],
)
def test_unexpected_groups_give_nothing(group: str) -> None:
    assert access_from_groups([group]) == Access(venues=(), tools=())


@pytest.mark.parametrize(
    "claim", [None, "/venues/A", {"/venues/A": True}, 7, [7, None, ["/venues/A"]]]
)
def test_a_malformed_groups_claim_gives_nothing(claim: object) -> None:
    assert access_from_groups(claim) == Access(venues=(), tools=())
