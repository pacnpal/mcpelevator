-- A disposable native workspace for the Notebook Studio example.
-- Document and kernel IDs identify instances. The editor maintains these independently.
CREATE TABLE kernels (
    id TEXT PRIMARY KEY NOT NULL,
    connected INTEGER NOT NULL CHECK (connected IN (0,1))
);
CREATE TABLE documents (
    id TEXT PRIMARY KEY NOT NULL,
    kernel TEXT NOT NULL,
    opened INTEGER NOT NULL CHECK (opened IN (0,1)),
    atomic_edits INTEGER NOT NULL CHECK (atomic_edits IN (0,1))
);
CREATE TABLE cells (
    document TEXT NOT NULL,
    id TEXT NOT NULL,
    revision TEXT NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY (document, id)
);
CREATE TRIGGER advance_revision BEFORE UPDATE OF source ON cells
WHEN NEW.revision = OLD.revision
BEGIN
    SELECT RAISE(ABORT, 'A cell edit requires a fresh revision');
END;

CREATE TABLE desktop (focused TEXT, connected INTEGER NOT NULL CHECK (connected IN (0,1)));
INSERT INTO desktop VALUES ('north', 1);
INSERT INTO kernels VALUES ('kernel-1', 1);
INSERT INTO documents VALUES ('north', 'kernel-1', 1, 1), ('south', 'kernel-1', 1, 1);
INSERT INTO cells VALUES ('north', 'summary', 'rev-7', 'sum(samples)'),
                         ('south', 'summary', 'rev-3', 'human work');
