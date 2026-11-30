from collections import Counter
from pathlib import Path

try:
    import yaml
except ModuleNotFoundError:
    import subprocess
    import sys

    subprocess.check_call([sys.executable, "-m", "pip", "install", "pyyaml"])

    import yaml


project_yaml_path = Path(__file__).parent / "projects.yaml"
funders_yaml_path = Path(__file__).parent / "funders.yaml"


def sort_order(project: dict):
    """Sort project yaml file for consistency.

    year(started): descending
    (year)end: descending [adds a placeholder if no end is specified]
    project name: alphabetical
    project town: alphabetical

    """
    project["end"] = project["end"] if "end" in project.keys() else 9999

    if project["end"] < project["year"]:
        raise ValueError(f"Project {project['name']!r} ends before it starts")

    return (
        -project["year"],
        -project["end"],
        project["name"],
        project["town"],
    )


def format_project(project_dict):
    result = {
        "year": project_dict["year"],
        "end": project_dict["end"],
        "name": project_dict["name"].strip(),
        "town": project_dict["town"].strip(),
        "url": project_dict["url"].strip(),
    }
    if "links" not in project_dict:
        result["links"] = []
    else:
        result["links"] = [link.strip() for link in project_dict["links"]]

    # The project's own site, when url is its university page
    if project_dict.get("website"):
        result["website"] = project_dict["website"].strip()

    # Link-check fields, maintained by src/check_links.py
    for key in (
        "archive",
        "url_status",
        "website_archive",
        "website_status",
        "checked",
        "previous_urls",
        "grants",
    ):
        if project_dict.get(key):
            result[key] = project_dict[key]

    result["visit"] = " ".join(
        [visit_link(result["url"], result.get("url_status"), result.get("archive"))]
        + (
            [
                visit_link(
                    result["website"],
                    result.get("website_status"),
                    result.get("website_archive"),
                    label="website",
                )
            ]
            if "website" in result
            else []
        )
        + [f'<a href="{url}">visit</a>' for url in result["links"]]
    )

    return result


def visit_link(url, status, archive, label="visit"):
    """Link to a page, or to its archived copy if the page is dead."""
    page, archived = (
        ("project page", "🏛️ archived") if label == "visit"
        else (f"project {label}", f"🏛️ archived {label}")
    )
    if status != "dead":
        return f'<a href="{url}">{label}</a>'
    if archive:
        return (
            f'<span title="The {page} is gone">🪦</span> '
            f'<a href="{archive}" title="Archived copy">{archived}</a>'
        )
    return f'<span title="The {page} is gone and no archived copy was found">🪦</span>'


def check_grants(projects_dicts):
    """Grants are FUNDER:reference, with FUNDER listed in funders.yaml."""
    with open(funders_yaml_path, "r", encoding="utf8") as f:
        funder_ids = {funder["id"] for funder in yaml.safe_load(f)}
    for project in projects_dicts:
        for grant in project.get("grants", []):
            funder, _, reference = grant.partition(":")
            if funder not in funder_ids or not reference:
                raise ValueError(
                    f"Project {project['name']!r} has grant {grant!r}:"
                    " expected FUNDER:reference with FUNDER in funders.yaml"
                )


def write_projects(projects_dicts):
    """Format, validate and sort projects, then write projects.yaml if changed."""
    with open(project_yaml_path, "r", encoding="utf8") as f:
        raw_yaml = f.read()

    projects_dicts = [format_project(project) for project in projects_dicts]

    names_count = Counter((proj["name"].strip() for proj in projects_dicts))

    duplicate_names = [
        (name, count) for name, count in names_count.items() if count > 1
    ]

    if len(duplicate_names) > 0:
        raise ValueError(f"Duplicate project name found: {duplicate_names}")

    check_grants(projects_dicts)

    sorted_projects = sorted(projects_dicts, key=sort_order)

    sorted_yaml = yaml.safe_dump(sorted_projects)

    if sorted_yaml != raw_yaml:
        with open(project_yaml_path, "w", encoding="utf8") as f:
            f.write(sorted_yaml)


if __name__ == "__main__":
    with open(project_yaml_path, "r", encoding="utf8") as f:
        write_projects(yaml.safe_load(f))
