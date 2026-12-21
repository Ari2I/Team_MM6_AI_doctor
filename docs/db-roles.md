# Роли PostgreSQL для A6

Разделение ролей базы данных в A4 не включается. Runtime-приложение продолжает
работать с текущей ролью Compose. Ниже зафиксирован порядок внедрения для A6.

## Предлагаемые роли

```sql
CREATE ROLE vrach_runtime LOGIN PASSWORD '<из секретного хранилища>';
CREATE ROLE vrach_migration LOGIN PASSWORD '<из секретного хранилища>';
CREATE ROLE vrach_audit_reader LOGIN PASSWORD '<из секретного хранилища>';
CREATE ROLE vrach_retention LOGIN PASSWORD '<из секретного хранилища>';
```

Пароли не хранятся в репозитории, `.env` или SQL-скриптах поставки.

`vrach_runtime` получает DML на рабочие таблицы и `INSERT` на `audit_events`.
Чтение аудита для admin endpoint выполняется через ограниченную reader-функцию,
которая возвращает только разрешённые поля и скрывает содержимое application events.

```sql
REVOKE ALL ON audit_events FROM vrach_runtime;
GRANT INSERT ON audit_events TO vrach_runtime;
GRANT USAGE ON SCHEMA public TO vrach_audit_reader;
GRANT EXECUTE ON FUNCTION public.read_audit_events(...) TO vrach_audit_reader;
```

`vrach_migration` владеет таблицами, partition-ами, триггерами и функциями. Runtime
не получает `ALTER`, `DROP`, `TRUNCATE`, смену владельца или права на триггеры.

`vrach_retention` получает только согласованную функцию dry-run и отдельную
процедуру retention после согласования срока хранения и legal hold. Прямой `DELETE`
из приложения запрещён.

## Порядок внедрения

1. Создать роли через внешний секретный процесс и запретить login для migration,
   если миграции запускаются только из CI.
2. Передать владение таблицами migration-роли и перепроверить владельца
   partition-ов `audit_events_default`.
3. Создать `read_audit_events` с фиксированным набором столбцов и тестами на
   отсутствие hash, token, cookie, password, filename и медицинских полей.
4. Выдать runtime только необходимые права и проверить `INSERT`, `SELECT`,
   `UPDATE`, `DELETE`, `TRUNCATE` отдельными PostgreSQL-тестами.
5. Создать retention-процесс после решения заказчика о сроке хранения.
6. Проверить восстановление backup и откат прав на отдельной синтетической базе.

До A6 роли, права и retention-процедура не меняются.
