/*
 * pg_shm.c — LD_PRELOAD SysV shared memory shim backed by /dev/shm files
 *
 * Older Android kernels (e.g. Linux 4.14) return ENOSYS/SIGSYS
 * for SysV shmget/shmat/shmdt/shmctl, and proot --sysvipc can deadlock initdb.
 * Compile inside proot Debian:
 *   gcc -shared -fPIC -O2 -pthread pg_shm.c -o /usr/local/lib/pg_shm.so
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ipc.h>
#include <sys/mman.h>
#include <sys/shm.h>
#include <sys/stat.h>
#include <unistd.h>

#define MAX_SHM_SLOTS 128

typedef struct {
    int in_use;
    int id;
    key_t key;
    size_t size;
    int fd;
    int marked_rmid;
    int nattch;
    char path[128];
} shm_slot_t;

typedef struct {
    int in_use;
    int slot_idx;
    void *addr;
    size_t size;
} attach_t;

static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;
static shm_slot_t g_slots[MAX_SHM_SLOTS];
static attach_t g_attaches[MAX_SHM_SLOTS * 4];
static int g_next_id = 1000;

static void maybe_cleanup_slot(int idx) {
    if (g_slots[idx].in_use && g_slots[idx].marked_rmid && g_slots[idx].nattch <= 0) {
        if (g_slots[idx].fd >= 0) {
            close(g_slots[idx].fd);
        }
        unlink(g_slots[idx].path);
        memset(&g_slots[idx], 0, sizeof(g_slots[idx]));
        g_slots[idx].fd = -1;
    }
}

int shmget(key_t key, size_t size, int shmflg) {
    pthread_mutex_lock(&g_lock);

    if (key != IPC_PRIVATE) {
        for (int i = 0; i < MAX_SHM_SLOTS; i++) {
            if (g_slots[i].in_use && g_slots[i].key == key && !g_slots[i].marked_rmid) {
                if ((shmflg & IPC_CREAT) && (shmflg & IPC_EXCL)) {
                    pthread_mutex_unlock(&g_lock);
                    errno = EEXIST;
                    return -1;
                }
                int id = g_slots[i].id;
                pthread_mutex_unlock(&g_lock);
                return id;
            }
        }
        if (!(shmflg & IPC_CREAT)) {
            pthread_mutex_unlock(&g_lock);
            errno = ENOENT;
            return -1;
        }
    }

    int free_idx = -1;
    for (int i = 0; i < MAX_SHM_SLOTS; i++) {
        if (!g_slots[i].in_use) {
            free_idx = i;
            break;
        }
    }
    if (free_idx < 0) {
        pthread_mutex_unlock(&g_lock);
        errno = ENOSPC;
        return -1;
    }

    int id = g_next_id++;
    char path[128];
    snprintf(path, sizeof(path), "/dev/shm/pg_shm_%ld_%d_%d",
             (long)getpid(), id, (int)key);

    int fd = open(path, O_CREAT | O_RDWR | O_CLOEXEC, 0600);
    if (fd < 0) {
        int saved = errno;
        pthread_mutex_unlock(&g_lock);
        errno = saved;
        return -1;
    }

    if (size == 0) {
        size = 4096;
    }
    if (ftruncate(fd, (off_t)size) != 0) {
        int saved = errno;
        close(fd);
        unlink(path);
        pthread_mutex_unlock(&g_lock);
        errno = saved;
        return -1;
    }

    g_slots[free_idx].in_use = 1;
    g_slots[free_idx].id = id;
    g_slots[free_idx].key = key;
    g_slots[free_idx].size = size;
    g_slots[free_idx].fd = fd;
    g_slots[free_idx].marked_rmid = 0;
    g_slots[free_idx].nattch = 0;
    snprintf(g_slots[free_idx].path, sizeof(g_slots[free_idx].path), "%s", path);

    pthread_mutex_unlock(&g_lock);
    return id;
}

void *shmat(int shmid, const void *shmaddr, int shmflg) {
    (void)shmaddr;
    pthread_mutex_lock(&g_lock);

    int idx = -1;
    for (int i = 0; i < MAX_SHM_SLOTS; i++) {
        if (g_slots[i].in_use && g_slots[i].id == shmid) {
            idx = i;
            break;
        }
    }
    if (idx < 0) {
        pthread_mutex_unlock(&g_lock);
        errno = EINVAL;
        return (void *)-1;
    }

    int prot = PROT_READ | ((shmflg & SHM_RDONLY) ? 0 : PROT_WRITE);
    void *addr = mmap(NULL, g_slots[idx].size, prot, MAP_SHARED, g_slots[idx].fd, 0);
    if (addr == MAP_FAILED) {
        int saved = errno;
        pthread_mutex_unlock(&g_lock);
        errno = saved;
        return (void *)-1;
    }

    for (int j = 0; j < MAX_SHM_SLOTS * 4; j++) {
        if (!g_attaches[j].in_use) {
            g_attaches[j].in_use = 1;
            g_attaches[j].slot_idx = idx;
            g_attaches[j].addr = addr;
            g_attaches[j].size = g_slots[idx].size;
            break;
        }
    }
    g_slots[idx].nattch++;

    pthread_mutex_unlock(&g_lock);
    return addr;
}

int shmdt(const void *shmaddr) {
    pthread_mutex_lock(&g_lock);

    for (int j = 0; j < MAX_SHM_SLOTS * 4; j++) {
        if (g_attaches[j].in_use && g_attaches[j].addr == shmaddr) {
            int idx = g_attaches[j].slot_idx;
            munmap((void *)shmaddr, g_attaches[j].size);
            g_attaches[j].in_use = 0;
            if (g_slots[idx].in_use) {
                g_slots[idx].nattch--;
                maybe_cleanup_slot(idx);
            }
            pthread_mutex_unlock(&g_lock);
            return 0;
        }
    }

    pthread_mutex_unlock(&g_lock);
    errno = EINVAL;
    return -1;
}

int shmctl(int shmid, int cmd, struct shmid_ds *buf) {
    pthread_mutex_lock(&g_lock);

    int idx = -1;
    for (int i = 0; i < MAX_SHM_SLOTS; i++) {
        if (g_slots[i].in_use && g_slots[i].id == shmid) {
            idx = i;
            break;
        }
    }
    if (idx < 0) {
        pthread_mutex_unlock(&g_lock);
        errno = EINVAL;
        return -1;
    }

    if (cmd == IPC_RMID) {
        g_slots[idx].marked_rmid = 1;
        maybe_cleanup_slot(idx);
        pthread_mutex_unlock(&g_lock);
        return 0;
    }

    if (cmd == IPC_STAT && buf != NULL) {
        memset(buf, 0, sizeof(*buf));
        buf->shm_segsz = g_slots[idx].size;
        buf->shm_nattch = (shmatt_t)g_slots[idx].nattch;
        buf->shm_perm.mode = 0600;
        pthread_mutex_unlock(&g_lock);
        return 0;
    }

    if (cmd == IPC_SET) {
        pthread_mutex_unlock(&g_lock);
        return 0;
    }

    pthread_mutex_unlock(&g_lock);
    errno = EINVAL;
    return -1;
}
