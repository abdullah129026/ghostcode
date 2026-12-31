/*
 * ghostcode-sandbox-launch: drop untrusted test code to a per-job UID.
 *
 * Installed setuid-root in the Docker image. The API (uid 10001) is the
 * only caller allowed; untrusted code already running as a sandbox UID
 * (20000-20063) cannot invoke it to change identity. The launcher does
 * the minimum as root, then irreversibly drops to the job UID before
 * exec: no supplementary groups, no_new_privs, scrubbed environment,
 * extra fds closed.
 *
 * Usage: ghostcode-sandbox-launch <uid> <workspace> <home> [--prepare]
 *        -- <argv...>
 *
 * --prepare (first command of a job only) hands the fresh clone and
 * throwaway home to the job UID: owner = job UID, group = API group
 * with group rwx and setgid dirs, so the API can still read .git for
 * the push and delete the tree afterwards, while other jobs' sandbox
 * UIDs get nothing (no world bits anywhere). Hardlinked regular files
 * are skipped: chowning one would hand the job an inode outside the
 * clone. Symlinks are lchown'ed, never followed.
 *
 * ponytail: a container/gVisor boundary is the real upgrade when the
 * host stops being $0; this is the strongest boundary one container
 * offers (see docs/adr/0001-auto-pr-sandbox.md).
 */
#define _GNU_SOURCE
#define _XOPEN_SOURCE 700

#include <dirent.h>
#include <errno.h>
#include <ftw.h>
#include <grp.h>
#include <limits.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

#define API_UID 10001
#define API_GID 10001
#define SANDBOX_UID_MIN 20000
#define SANDBOX_UID_MAX 20063

static uid_t g_uid;

static int prepare_one(const char *path, const struct stat *st, int type,
                       struct FTW *ftw) {
    (void)type;
    (void)ftw;
    if (S_ISREG(st->st_mode) && st->st_nlink > 1) {
        return 0; /* hardlink: inode may live outside the clone */
    }
    if (lchown(path, g_uid, API_GID) != 0) {
        perror(path);
        return -1;
    }
    if (S_ISDIR(st->st_mode)) {
        if (chmod(path, 02770) != 0) {
            perror(path);
            return -1;
        }
    } else if (S_ISREG(st->st_mode)) {
        mode_t mode = (st->st_mode & 0111) ? 0770 : 0660;
        if (chmod(path, mode) != 0) {
            perror(path);
            return -1;
        }
    } else if (!S_ISLNK(st->st_mode)) {
        fprintf(stderr, "sandbox-launch: refusing special file %s\n", path);
        return -1;
    }
    return 0;
}

static int prepare_tree(const char *path) {
    /* FTW_PHYS: never follow symlinks out of the clone. */
    return nftw(path, prepare_one, 32, FTW_PHYS);
}

/* Only API tempdirs may be handed over: /tmp/ghostcode-pr-* (clone)
 * and /tmp/ghostcode-sandbox-home-* (throwaway home), canonical, so a
 * symlink component cannot redirect the chown elsewhere. */
static int valid_dir(const char *path, const char *prefix) {
    char real[PATH_MAX];
    struct stat st;
    const char *base;
    if (!realpath(path, real) || strcmp(real, path) != 0) {
        return 0;
    }
    if (strncmp(path, "/tmp/", 5) != 0) {
        return 0;
    }
    base = path + 5;
    if (strchr(base, '/') != NULL ||
        strncmp(base, prefix, strlen(prefix)) != 0) {
        return 0;
    }
    if (lstat(path, &st) != 0 || !S_ISDIR(st.st_mode)) {
        return 0;
    }
    return 1;
}

/* --reap: kill every surviving process of the job UID before the API
 * releases the UID slot. A detached setsid grandchild otherwise keeps
 * the UID and gains owner access to the next job that reuses it. The
 * API user cannot signal another UID, so this runs here as root.
 * Loops until a full /proc scan finds none (a not-yet-killed process
 * can fork; the next scan catches the child). Zombies are skipped:
 * they hold no access and only their parent can clear them. */
static int reap_uid(void) {
    int attempt;
    for (attempt = 0; attempt < 100; attempt++) {
        DIR *proc = opendir("/proc");
        struct dirent *entry;
        int found = 0;
        if (!proc) {
            perror("sandbox-launch: opendir /proc");
            return -1;
        }
        while ((entry = readdir(proc)) != NULL) {
            char status_path[64];
            char line[256];
            FILE *f;
            long pid;
            char *end = NULL;
            int zombie = 0;
            long euid = -1;
            pid = strtol(entry->d_name, &end, 10);
            if (!end || *end != '\0' || pid <= 1 || pid == getpid()) {
                continue;
            }
            snprintf(status_path, sizeof(status_path),
                     "/proc/%ld/status", pid);
            f = fopen(status_path, "r");
            if (!f) {
                continue; /* exited between scan and open */
            }
            while (fgets(line, sizeof(line), f)) {
                if (strncmp(line, "State:", 6) == 0) {
                    zombie = strchr(line, 'Z') != NULL;
                } else if (strncmp(line, "Uid:", 4) == 0) {
                    long ruid;
                    if (sscanf(line + 4, "%ld %ld", &ruid, &euid) != 2) {
                        euid = -1;
                    }
                }
            }
            fclose(f);
            if (euid == (long)g_uid && !zombie) {
                found = 1;
                kill((pid_t)pid, SIGKILL);
            }
        }
        closedir(proc);
        if (!found) {
            return 0;
        }
        usleep(20000);
    }
    fprintf(stderr, "sandbox-launch: reap did not converge\n");
    return -1;
}

static void scrub_env(const char *home) {
    static const char *keep[] = {
        "LANG", "CI", "PIP_NO_CACHE_DIR", "PIP_DISABLE_PIP_VERSION_CHECK",
        "NPM_CONFIG_AUDIT", "NPM_CONFIG_FUND", NULL,
    };
    char *saved[8];
    int i;
    for (i = 0; keep[i]; i++) {
        const char *value = getenv(keep[i]);
        saved[i] = value ? strdup(value) : NULL;
    }
    clearenv();
    setenv("PATH", "/usr/local/bin:/usr/bin:/bin", 1);
    setenv("HOME", home, 1);
    setenv("GIT_TERMINAL_PROMPT", "0", 1);
    for (i = 0; keep[i]; i++) {
        if (saved[i]) {
            setenv(keep[i], saved[i], 1);
            free(saved[i]);
        }
    }
}

int main(int argc, char **argv) {
    char *end = NULL;
    long uid;
    const char *workspace, *home;
    int prepare = 0;
    int reap = 0;
    int i = 4;

    if (argc < 6) {
        fprintf(stderr, "usage: sandbox-launch <uid> <workspace> <home> "
                        "[--prepare] -- <argv...>\n");
        return 126;
    }
    if (getuid() != API_UID && getuid() != 0) {
        fprintf(stderr, "sandbox-launch: caller not allowed\n");
        return 126;
    }
    uid = strtol(argv[1], &end, 10);
    if (!end || *end != '\0' || uid < SANDBOX_UID_MIN ||
        uid > SANDBOX_UID_MAX) {
        fprintf(stderr, "sandbox-launch: uid out of range\n");
        return 126;
    }
    g_uid = (uid_t)uid;
    workspace = argv[2];
    home = argv[3];
    if (!valid_dir(workspace, "ghostcode-pr-") ||
        !valid_dir(home, "ghostcode-sandbox-home-")) {
        fprintf(stderr, "sandbox-launch: workspace/home not allowed\n");
        return 126;
    }
    if (strcmp(argv[i], "--prepare") == 0) {
        prepare = 1;
        i++;
    } else if (strcmp(argv[i], "--reap") == 0) {
        reap = 1;
        i++;
    }
    if (i >= argc || strcmp(argv[i], "--") != 0 || i + 1 >= argc) {
        fprintf(stderr, "sandbox-launch: missing command\n");
        return 126;
    }
    i++;

    if (prepare) {
        if (prepare_tree(workspace) != 0 || prepare_tree(home) != 0) {
            fprintf(stderr, "sandbox-launch: prepare failed\n");
            return 126;
        }
    }
    if (reap) {
        return reap_uid() == 0 ? 0 : 126;
    }

    /* Irreversible drop. Order matters: groups, gid, then uid. */
    if (setgroups(0, NULL) != 0 || setgid(g_uid) != 0 ||
        setuid(g_uid) != 0) {
        perror("sandbox-launch: drop privileges");
        return 126;
    }
    if (getuid() != g_uid || geteuid() != g_uid ||
        getgid() != g_uid || getegid() != g_uid) {
        fprintf(stderr, "sandbox-launch: privilege drop incomplete\n");
        return 126;
    }
    if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0 ||
        prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0) {
        perror("sandbox-launch: prctl");
        return 126;
    }
    umask(0007); /* group (API) keeps access; world gets nothing */
    if (chdir(workspace) != 0) {
        perror("sandbox-launch: chdir");
        return 126;
    }
    scrub_env(home);
#ifdef SYS_close_range
    syscall(SYS_close_range, 3, ~0U, 0);
#endif
    execvp(argv[i], &argv[i]);
    perror("sandbox-launch: exec");
    return 127;
}
