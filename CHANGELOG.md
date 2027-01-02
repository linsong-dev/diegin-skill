<!-- A1_DELIVER_PRE: public changelog is UTF-8 BOM + CRLF. -->
# Changelog

## v1.4.0 / 3.10.51 运行工作集与可信状态 2027-01-02

- Adapter 默认空载，Core 按操作补载明确空间；mood 与自我回声不再触发完整核心构造。
- UID 读取、更新、删除、空间枚举和统计以 SQLite 为权威；关系端点支持数据库补读并新增 target 索引。
- 关系删除与单元删除同事务级联，维护保留与衰减共用单写连接；移除墙钟检索超时和跨轮快速缓存。
- fail-open 契约响应标记 `unverified`，只有同 session、同 round 的已验证 allow 可复用。
- 真源升级到 v1.4.0，补齐运行工作集、关系完整性、可信降级和基础设施预算边界。

## 3.10.50 - 2027-01-02

- Removed personal development, promotion, operational-history and runtime-rule
  assets from the public source tree.
- Published generic base seeds under config/seeds instead of learned rules.
- Updated public entry documentation to the v1.3.5 ten-chapter contract.
- Documentation-only release; runtime behavior remains v1.3.5.

## 3.10.49 - 2027-01-02

- Adopted the v1.3.5 eleven-space and three-chamber Shalou contract.
- Added explicit purpose-scoped reads, legacy-space migration, bounded
  candidates and W10/W02 verification closure.

## 3.10.48 - 2027-01-01

- Published the sanitized v1.3.4-rc6 self-use runtime and source audit package.
