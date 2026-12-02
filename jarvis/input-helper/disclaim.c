// disclaim: run a command as its OWN TCC-responsible process (test helper).
// A child normally inherits its parent's TCC responsibility (e.g. a terminal app's grant).
// This uses the same libSystem call Terminal/iTerm use, so the child is judged on its own
// signature, as a LaunchAgent-started instance would be. Build: clang -o disclaim disclaim.c
#include <errno.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <sys/wait.h>

extern int responsibility_spawnattrs_setdisclaim(posix_spawnattr_t *attrs, int disclaim);
extern char **environ;

static pid_t child = 0;
static void forward(int sig) { if (child > 0) kill(child, sig); }

int main(int argc, char **argv) {
    if (argc < 2) { fprintf(stderr, "usage: disclaim <cmd> [args...]\n"); return 64; }
    posix_spawnattr_t attr;
    posix_spawnattr_init(&attr);
    if (responsibility_spawnattrs_setdisclaim(&attr, 1) != 0) { perror("setdisclaim"); return 70; }
    pid_t pid;
    int rc = posix_spawnp(&pid, argv[1], NULL, &attr, &argv[1], environ);
    if (rc != 0) { fprintf(stderr, "spawn %s: %d\n", argv[1], rc); return 127; }
    child = pid;
    signal(SIGTERM, forward);
    signal(SIGINT, forward);
    int st = 0;
    while (waitpid(pid, &st, 0) < 0) { if (errno != EINTR) { perror("waitpid"); return 70; } }
    return WIFEXITED(st) ? WEXITSTATUS(st) : 128 + WTERMSIG(st);
}
