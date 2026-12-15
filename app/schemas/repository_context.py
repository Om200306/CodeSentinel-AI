from pydantic import BaseModel, Field


class FunctionSymbol(BaseModel):
    name: str
    file_path: str
    start_line: int
    end_line: int
    parameters: list[str] = Field(default_factory=list)
    return_annotation: str | None = None
    is_async: bool = False
    is_method: bool = False
    class_name: str | None = None
    calls: list[str] = Field(default_factory=list)
    decorators: list[str] = Field(default_factory=list)
    has_try_except: bool = False


class ClassSymbol(BaseModel):
    name: str
    file_path: str
    start_line: int
    end_line: int
    bases: list[str] = Field(default_factory=list)
    methods: list[str] = Field(default_factory=list)
    decorators: list[str] = Field(default_factory=list)


class ImportEdge(BaseModel):
    source_file: str
    module: str
    imported_names: list[str] = Field(default_factory=list)
    resolved_file: str | None = None
    is_relative: bool = False
    line: int | None = None


class FileAnalysisSummary(BaseModel):
    file_path: str
    language: str
    line_count: int
    role: str = "module"
    functions: list[FunctionSymbol] = Field(default_factory=list)
    classes: list[ClassSymbol] = Field(default_factory=list)
    imports: list[ImportEdge] = Field(default_factory=list)
    exports: list[str] = Field(default_factory=list)


class DependencyGraph(BaseModel):
    edges: dict[str, list[str]] = Field(default_factory=dict)
    reverse_edges: dict[str, list[str]] = Field(default_factory=dict)
    external_dependencies: list[str] = Field(default_factory=list)


class RepositoryContext(BaseModel):
    repository: str
    branch: str
    commit_sha: str
    languages: dict[str, int] = Field(default_factory=dict)
    frameworks: list[str] = Field(default_factory=list)
    key_directories: list[str] = Field(default_factory=list)
    entry_points: list[str] = Field(default_factory=list)
    components: dict[str, list[str]] = Field(default_factory=dict)
    files: dict[str, FileAnalysisSummary] = Field(default_factory=dict)
    dependency_graph: DependencyGraph = Field(default_factory=DependencyGraph)
    architecture_summary: str = ""
