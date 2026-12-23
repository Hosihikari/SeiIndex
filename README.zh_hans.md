# SeiIndex

[English](README.md) | [简体中文](README.zh_hans.md)

Seiko 的官方静态索引。Seiko 把它当作普通源使用：

```hocon
sources = [
  { id = "official", index = "https://raw.githubusercontent.com/Hosihikari/SeiIndex/main/index.json" }
]
```

`sk init` 默认写入这个源。这个 URL 只是默认值：任何同布局的静态 HTTPS 索引或本地目录都可以使用，私有索引使用同一格式。

## 布局

```
index.json          schemaVersion、generatedBy，以及 `sk search` 使用的 sei 名称列表
sei/<name>.json     一个 sei 的全部版本与构件
```

任何项目都可以通过提交 issue 表单提交自己的 `sei/<name>.json`；索引机器人会把它转成 pull request。没有 `sk publish`；构件托管由发布者自己负责，本仓库只记录稳定的 URL 与校验和。

## 提交 sei

1. 构建一个根目录含 `sei.json` 与载荷的 tar 或 zip 归档。优先使用扩展名为 `.sei` 的 tar 归档（例如 `hello-seiko-win-x64.sei`）：未压缩，或用 deflate、zlib、gzip、Brotli 压缩；zip 使用 Stored、Deflate 或 Deflate64 条目。格式按字节识别，不依赖扩展名。允许嵌套目录；载荷路径相对安装根部署。
2. 将该归档托管在稳定、公开的 URL。最简单的是钉在标签上的 GitHub Release 资产；对象存储与静态站点也可以。
3. 打开 **Submit a sei version** issue：https://github.com/Hosihikari/SeiIndex/issues/new?template=sei-submission.yml，填写 sei 名称与完整的版本条目 JSON（构件、可选的依赖与选择器）。
4. 对本仓库有写权限的账号会自动处理；其他作者需要维护者添加 `index-submission` 标签。
5. 索引机器人把条目追加到 `sei/<name>.json`、把名称加入 `index.json`、打开 pull request、批准 GitHub 为该 PR 暂扣的 **Validate index** 运行，并启用自动合并。校验通过后 PR 自动合并，合并落地后由提交任务关闭 issue。

pull request 不是提交渠道。组织外作者提交的、只改动索引数据的 PR 会被关闭并指向 issue 表单；维护者仍可以用 PR 做其他改动。索引机器人的 PR 只改数据，且不会由外部贡献者创建。

提交 issue 在 PR 校验期间带 `validation-pending` 标签；校验不通过改为 `validation-failed`，通过则改为 `validation-passed`。PR 正文包含 `Closes #<issue>`，供人工合并时关闭 issue；自动合并以机器人身份运行，因此提交任务会在合并落地后显式关闭 issue。30 天内未通过校验的提交 issue 会以 not planned 关闭。

## 合并

有写权限的账号与机器人提交的纯数据 PR 会自动启用 GitHub 自动合并；**Validate index** 的 `validate` 检查通过后，直接 squash 合并，不再另行审查。

改动其他文件（包括 `.github/` 与本 README）的 PR 不会自动合并，由维护者审查后合并。这样 CI 改动就不会进入自动合并——否则一个能改工作流的 PR 就能自己满足检查。

sei 名称必须可安全用作路径：不能含 `/`、`\`、`:`、`*`、`?`、`"`、`<`、`>`、`|`，不能含控制字符，不能以空格或点开头或结尾。文件名、`name` 字段与 `index.json` 中的条目必须一致。

## 项目元数据

每个 `sei/<name>.json` 都带一个 `project` 对象，客户端在 `sk search` 与 `sk info` 中展示：

| 字段 | 说明 |
| --- | --- |
| `description` | 必填。单行简介，显示在搜索结果里。 |
| `authors` | 必填。展示名，不是账号。 |
| `license` | 必填。SPDX 表达式，如 `MIT` 或 `GPL-3.0-only`。 |
| `tags` | 可选标签，供 `sk search --tag` 使用。 |
| `projectUrl` | 可选的项目主页（HTTPS）。 |
| `repositoryUrl`、`repositoryType` | 可选的源码位置；给了 URL 就必须给 `repositoryType`。 |

已存在的条目只能改 `project`、`unlisted` 与 `deprecated` 这三个包级字段。

维护者文件（`sei-index.json`）形状相同，但不含 `upstream`、`maintainers` 与 `source*`；那些属于索引侧。

### 源侧覆盖

索引维护者可以在不动维护者数据的前提下退役某个版本或追加安全信息：

- `sourceYanked: true` 退役版本；`sourceAdvisories` 追加 advisory。
- `sourceUnlisted` 与 `sourceDeprecated` 在包级做同样的事。
- 客户端把覆盖合并进标准字段，旧客户端同样生效。

## catalog.json

`catalog.json` 由镜像生成，支撑一次请求的搜索与 `--tag`/`--license` 过滤。任何改动后用 `sk index catalog .` 重新生成；过期时 CI 失败。

## 规则

- **版本不可变。** 只能追加新版本；不得修改已有版本条目或删除版本。
- **已有版本只能改 `yanked` 与 `deprecated`。** `yanked: true` 会让新解析忽略该版本，但锁回放仍可使用；`deprecated` 是给人看的迁移提示。
- **不得删除 sei 或版本。** 退役方式是 yank 或 deprecate。
- **`index.json` 的 `sei` 列表只能增长。** 删除名称会破坏搜索，会被拒绝。
- **构件必须是 tar 或 zip 归档**，根目录恰好一份 `sei.json`。优先使用扩展名为 `.sei` 的 tar（未压缩，或 deflate、zlib、gzip、Brotli 压缩）；也接受 zip（Stored、Deflate、Deflate64）与其他扩展名。格式按字节识别，扩展名只是约定，同一索引可混用 tar 与 zip 构件。
- **索引条目必须与内嵌 `sei.json` 一致**：`schemaVersion`、`name`、`version`、两个作用域的四类关系、`rid`、`layout` 与 `modes`。
- **校验和必须精确。** `sha256` 是 64 位小写十六进制，`size` 是归档字节数；CI 会下载每个构件并核对两者。

## Schema

`index.json`：

```json
{
  "schemaVersion": 2,
  "generatedBy": "SeiIndex maintainers",
  "sei": ["hello-seiko"]
}
```

`sei/hello-seiko.json`：

```json
{
  "schemaVersion": 2,
  "name": "hello-seiko",
  "project": {
    "description": "本 README 中使用的示例 sei。",
    "authors": ["example"],
    "license": "MIT",
    "tags": ["example"],
    "repositoryUrl": "https://github.com/example/hello-seiko",
    "repositoryType": "git"
  },
  "versions": [
    {
      "version": "1.0.0",
      "dependencies": [
        { "name": "hosihikari", "version": "[1.1.0,1.2.0)" }
      ],
      "prerequisites": [],
      "optionalPeers": [],
      "conflicts": [],
      "artifacts": [
        {
          "rid": "win-x64",
          "dependencies": [],
          "prerequisites": [
            { "name": "hosihikari-hosting-levilamina", "version": "*" }
          ],
          "optionalPeers": [],
          "conflicts": [],
          "layout": "root",
          "source": {
            "url": "https://github.com/example/hello-seiko/releases/download/v1.0.0/hello-seiko-win-x64.sei",
            "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
            "size": 12345
          }
        }
      ],
      "yanked": false,
      "deprecated": null
    }
  ]
}
```

该构件的归档根级 `sei.json`：

```json
{
  "schemaVersion": 2,
  "name": "hello-seiko",
  "version": "1.0.0",
  "dependencies": [
    { "name": "hosihikari", "version": "[1.1.0,1.2.0)" }
  ],
  "prerequisites": [],
  "optionalPeers": [],
  "conflicts": [],
  "artifact": {
    "rid": "win-x64",
    "dependencies": [],
    "prerequisites": [
      { "name": "hosihikari-hosting-levilamina", "version": "*" }
    ],
    "optionalPeers": [],
    "conflicts": [],
    "layout": "root",
    "modes": { "hello-seiko": "0755" }
  }
}
```

字段：

- `version` 使用 NuGet SemVer。默认排除预发布版，除非声明中要求。
- `dependencies[].version` 是 NuGet 版本范围；`null`、省略或 `"*"` 表示任意版本。
- 关系分版本级（版本对象上）与构件级（构件对象内）。`prerequisites` 必须已在图中，并参与构件选择；`optionalPeers` 存在时必须匹配；`conflicts` 排除版本。
- `rid` 匹配目标平台，例如 `win-x64` 或 `linux-arm64`。平台无关的构件省略 `rid`。
- `layout` 为 `root`（或省略）。其他形状暂不支持。
- `modes` 只属于内嵌 `sei.json`；它设置 Unix 可执行位，例如 `{ "sk": "0755" }`。Windows 忽略。

每个版本至少需要一个构件；同一版本中的两个构件不能有相同的 `rid` 与 `prerequisites`。

## 维护者发布的索引

已登记的包由维护者在自己仓库或站点发布的 `sei-index.json` 镜像而来；上面的规则不变，只是作用在那个文件上。

- **登记**用 *Register a sei* 表单（名字 + URL）。维护者打上 `register-approved` 后，机器人拉取、校验并开 PR。
- **刷新**每六小时一次，也可用 *Refresh a registered sei* 表单立即触发。触发者的登录名必须在包的 `maintainers` 里。
- **镜像是严格追加**：只追加新版本，`project` 与退役文案可改；改写或删除版本会让刷新失败，必须发新版本。
- **源侧覆盖属于索引侧**：`sourceYanked`、`sourceAdvisories`、`sourceUnlisted`、`sourceDeprecated` 存在镜像里，并在每次刷新后保留。
- **`upstream` 与 `maintainers` 也属于索引侧**；维护者文件不得声明它们。
- **维护者变更**走 *Change maintainers* 表单，必须由现任维护者发起；移除最后一人需要索引维护者打 `maintainers-approved`。


维护者文件使用同一套 `SeiIndex` schema 加 `project`，不含任何索引侧字段。推送前用 `sk index verify ./sei-index.json --strict` 本地校验。

## 发布自动化

`.github/actions/sei-release` 是一个复合 action：从已经上传好的发布附件写出 `sei-index.json`——读每个附件根部的 `sei.json`，记录 URL、摘要与大小，构件不变时复用版本条目，已发布版本被改写则失败。`.github/templates/release-sei.yml` 是可复制的工作流起点，默认构建 `.sei` tar 归档。文件尚不存在或缺少 `project` 元数据时提供 `project`；已有的 `project` 会原样保留。

```yaml
- uses: Hosihikari/SeiIndex/.github/actions/sei-release@main
  with:
    index-path: sei-index.json
    project: |
      { "description": "Example sei.", "authors": ["you"], "license": "MIT" }
    artifacts: |
      [{ "rid": "win-x64", "path": "dist/hello.sei", "url": "https://github.com/you/repo/releases/download/v1.0.0/hello.sei" }]
```

action 用你自己仓库的权限运行，从不接触本索引；随后由刷新流程取用。

## 本地校验

```bash
sk index verify . --check-artifacts --strict
sk index catalog . --check
```

提交 CI 还会对单个 `sei-index.json` 运行 `sk index verify`；文件模式检查同一套规则，不需要周边索引。

命令会打印发现的问题，出错时以非零退出（`--strict` 时警告也算失败）。`--json` 输出 Seiko 常用的信封。CI 使用固定版本的 `sk` 运行同一命令，并用 `git diff` 检查追加规则。0.3 的 schema 迁移是规则的一次性例外；迁移完成后版本重新只追加。

## 许可证

- 索引数据（`index.json`、`catalog.json`、`sei/*.json`）与发布工作流模板（`.github/templates/release-sei.yml`）：[MIT No Attribution](LICENSE)（MIT-0），客户端、镜像与搜索服务可自由复制和再分发数据，模板可直接复制进你的仓库、无需署名。
- 仓库代码（`.github/`、`scripts/`）：[MIT](LICENSE-CODE)。

`sei/*.json` 中来自维护者 `sei-index.json` 的元数据（project 字段、版本、构件 URL 与校验和）仍归各维护者自己，本仓库只做收录。
