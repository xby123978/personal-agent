// 「需求助手」小程序：只负责启动 poll.sh。
// macOS 按“由谁启动”判断桌面访问权限，所以用它代替 /bin/bash 作为后台任务入口，只需授权它一个。
// 由 setup.sh install 编译，POLL 是 poll.sh 的完整路径。必须 spawn 而不是 exec，否则身份会变成 bash。
#include <spawn.h>
#include <stdio.h>
#include <sys/wait.h>
extern char **environ;

int main(void) {
  char *args[] = {"/bin/bash", POLL, NULL};
  pid_t pid;
  int status;
  if (posix_spawn(&pid, args[0], NULL, NULL, args, environ) != 0) { perror("posix_spawn"); return 1; }
  if (waitpid(pid, &status, 0) < 0) { perror("waitpid"); return 1; }
  return WIFEXITED(status) ? WEXITSTATUS(status) : 1;
}
