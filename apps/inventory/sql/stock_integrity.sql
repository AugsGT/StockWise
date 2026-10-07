-- Rules the database enforces, whatever code writes the rows.
-- Triggers only reject changes; they never write data. They assume READ COMMITTED.

CREATE SEQUENCE seq_receipt;
CREATE SEQUENCE seq_sale;
CREATE SEQUENCE seq_return;
CREATE SEQUENCE seq_purchase_order;

---------------------------------------------------------------- movement rows
ALTER TABLE stock_movement ADD CONSTRAINT movement_one_source CHECK (
    num_nonnulls(receipt_line_id, allocation_id, return_line_id, wastage_id, adjustment_id, stocktake_line_id) = 1
);

ALTER TABLE stock_movement ADD CONSTRAINT movement_type_sign_source CHECK (
    CASE movement_type
        WHEN 'OPENING'          THEN quantity > 0 AND receipt_line_id IS NOT NULL
        WHEN 'RECEIPT'          THEN quantity > 0 AND receipt_line_id IS NOT NULL
        WHEN 'RECEIPT_REVERSAL' THEN quantity < 0 AND receipt_line_id IS NOT NULL
        WHEN 'SALE'             THEN quantity < 0 AND allocation_id IS NOT NULL
        WHEN 'SALE_CANCEL'      THEN quantity > 0 AND allocation_id IS NOT NULL
        WHEN 'RETURN'           THEN quantity > 0 AND return_line_id IS NOT NULL
        WHEN 'WASTAGE'          THEN quantity < 0 AND wastage_id IS NOT NULL
        WHEN 'EXPIRY_DISPOSAL'  THEN quantity < 0 AND wastage_id IS NOT NULL
        WHEN 'ADJUSTMENT'       THEN quantity <> 0 AND num_nonnulls(adjustment_id, stocktake_line_id) = 1
        ELSE false
    END
);

ALTER TABLE stock_movement ADD CONSTRAINT movement_balance_non_negative CHECK (balance_after >= 0);

-- A source document has each effect at most once.
CREATE UNIQUE INDEX movement_receipt_once ON stock_movement (receipt_line_id, movement_type) WHERE receipt_line_id IS NOT NULL;
CREATE UNIQUE INDEX movement_allocation_once ON stock_movement (allocation_id, movement_type) WHERE allocation_id IS NOT NULL;
CREATE UNIQUE INDEX movement_return_once ON stock_movement (return_line_id) WHERE return_line_id IS NOT NULL;
CREATE UNIQUE INDEX movement_wastage_once ON stock_movement (wastage_id) WHERE wastage_id IS NOT NULL;
CREATE UNIQUE INDEX movement_adjustment_once ON stock_movement (adjustment_id) WHERE adjustment_id IS NOT NULL;
CREATE UNIQUE INDEX movement_stocktake_once ON stock_movement (stocktake_line_id) WHERE stocktake_line_id IS NOT NULL;

-- A movement's product is its batch's product; the same for order lines on receipts.
ALTER TABLE stock_movement ADD CONSTRAINT movement_batch_product_fk
    FOREIGN KEY (batch_id, product_id) REFERENCES inventory_batch (id, product_id);
ALTER TABLE goods_receipt_line ADD CONSTRAINT receipt_line_po_product_fk
    FOREIGN KEY (po_line_id, product_id) REFERENCES po_line (id, product_id);

---------------------------------------------------------------- functions
CREATE FUNCTION reject_rule(p_rule text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'RULE %', p_rule USING ERRCODE = 'check_violation';
END $$;

CREATE FUNCTION forbid_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM reject_rule('append_only ' || TG_TABLE_NAME);
    RETURN NULL;
END $$;

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['stock_movement', 'goods_receipt_line', 'sale_line', 'sale_allocation', 'sale_return',
                             'sale_return_line', 'wastage_record', 'stock_adjustment', 'payment', 'audit_event']
    LOOP
        EXECUTE format('CREATE TRIGGER %I BEFORE UPDATE OR DELETE ON %I FOR EACH ROW EXECUTE FUNCTION forbid_change()',
                       t || '_append_only', t);
    END LOOP;
END $$;

CREATE FUNCTION check_movement() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    b inventory_batch;
    prior numeric;
    ok boolean;
BEGIN
    -- Serialises all movements of one batch.
    SELECT * INTO b FROM inventory_batch WHERE id = NEW.batch_id FOR UPDATE;
    IF EXISTS (SELECT 1 FROM stock_movement WHERE batch_id = b.id AND movement_type = 'RECEIPT_REVERSAL') THEN
        PERFORM reject_rule('batch_reversed');
    END IF;
    SELECT coalesce(sum(quantity), 0) INTO prior FROM stock_movement WHERE batch_id = b.id;
    IF NEW.balance_after <> prior + NEW.quantity THEN
        PERFORM reject_rule('balance_after');
    END IF;

    IF NEW.movement_type IN ('OPENING', 'RECEIPT') THEN
        SELECT b.receipt_line_id = l.id AND l.qty = NEW.quantity AND b.qty_received = NEW.quantity
               AND l.product_id = b.product_id AND r.status = 'POSTED'
               AND (r.kind = 'OPENING') = (NEW.movement_type = 'OPENING')
          INTO ok FROM goods_receipt_line l JOIN goods_receipt r ON r.id = l.receipt_id
         WHERE l.id = NEW.receipt_line_id;
    ELSIF NEW.movement_type = 'RECEIPT_REVERSAL' THEN
        -- Only a batch whose single movement is its receipt may be reversed, even if
        -- later movements cancel each other out.
        IF (SELECT count(*) FROM stock_movement WHERE batch_id = b.id) <> 1 THEN
            PERFORM reject_rule('reversal_has_downstream_movements');
        END IF;
        ok := b.receipt_line_id = NEW.receipt_line_id AND NEW.quantity = -b.qty_received;
    ELSIF NEW.movement_type IN ('SALE', 'SALE_CANCEL') THEN
        SELECT a.batch_id = b.id
               AND NEW.quantity = CASE WHEN NEW.movement_type = 'SALE' THEN -a.qty ELSE a.qty END
               AND CASE WHEN NEW.movement_type = 'SALE'
                        THEN s.status = 'COMPLETED' AND b.hold_status = 'AVAILABLE'
                             AND (b.expiry_date IS NULL OR b.expiry_date >= s.business_date)
                        ELSE s.status = 'CANCELLED' END
          INTO ok FROM sale_allocation a JOIN sale_line l ON l.id = a.sale_line_id JOIN sale s ON s.id = l.sale_id
         WHERE a.id = NEW.allocation_id;
    ELSIF NEW.movement_type = 'RETURN' THEN
        SELECT target_batch_id = b.id AND qty = NEW.quantity INTO ok
          FROM sale_return_line WHERE id = NEW.return_line_id;
    ELSIF NEW.movement_type IN ('WASTAGE', 'EXPIRY_DISPOSAL') THEN
        SELECT batch_id = b.id AND qty = -NEW.quantity
               AND (kind = 'EXPIRY') = (NEW.movement_type = 'EXPIRY_DISPOSAL')
          INTO ok FROM wastage_record WHERE id = NEW.wastage_id;
    ELSIF NEW.adjustment_id IS NOT NULL THEN
        SELECT batch_id = b.id AND qty = NEW.quantity INTO ok FROM stock_adjustment WHERE id = NEW.adjustment_id;
    ELSE
        SELECT l.batch_id = b.id AND l.decision = 'ACCEPT' AND s.status = 'APPROVED'
               AND NEW.quantity = l.counted_qty - l.expected_at_count
          INTO ok FROM stocktake_line l JOIN stocktake_session s ON s.id = l.session_id
         WHERE l.id = NEW.stocktake_line_id;
    END IF;
    IF ok IS NOT TRUE THEN
        PERFORM reject_rule('movement_matches_source ' || NEW.movement_type);
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER movement_check BEFORE INSERT ON stock_movement FOR EACH ROW EXECUTE FUNCTION check_movement();

-- A batch's identity never changes; only its balance and hold status do.
CREATE FUNCTION batch_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (NEW.product_id, NEW.supplier_id, NEW.receipt_line_id, NEW.parent_batch_id, NEW.batch_number,
        NEW.mfg_date, NEW.expiry_date, NEW.received_at, NEW.unit_cost, NEW.qty_received)
       IS DISTINCT FROM
       (OLD.product_id, OLD.supplier_id, OLD.receipt_line_id, OLD.parent_batch_id, OLD.batch_number,
        OLD.mfg_date, OLD.expiry_date, OLD.received_at, OLD.unit_cost, OLD.qty_received) THEN
        PERFORM reject_rule('batch_immutable');
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER batch_immutable BEFORE UPDATE ON inventory_batch FOR EACH ROW EXECUTE FUNCTION batch_immutable();

CREATE FUNCTION check_allocation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (SELECT product_id FROM sale_line WHERE id = NEW.sale_line_id)
       <> (SELECT product_id FROM inventory_batch WHERE id = NEW.batch_id) THEN
        PERFORM reject_rule('allocation_product');
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER allocation_check BEFORE INSERT ON sale_allocation FOR EACH ROW EXECUTE FUNCTION check_allocation();

CREATE FUNCTION check_return_line() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    s sale;
    r sale_return;
    a sale_allocation;
    t inventory_batch;
BEGIN
    SELECT * INTO r FROM sale_return WHERE id = NEW.sale_return_id;
    -- Locking the sale serialises all returns and the cancellation of it.
    SELECT * INTO s FROM sale WHERE id = r.sale_id FOR UPDATE;
    SELECT * INTO a FROM sale_allocation WHERE id = NEW.allocation_id;
    SELECT * INTO t FROM inventory_batch WHERE id = NEW.target_batch_id;
    IF s.status <> 'COMPLETED' THEN PERFORM reject_rule('return_on_cancelled_sale'); END IF;
    IF (SELECT sale_id FROM sale_line WHERE id = a.sale_line_id) <> s.id THEN
        PERFORM reject_rule('return_wrong_sale');
    END IF;
    IF NEW.qty + (SELECT coalesce(sum(qty), 0) FROM sale_return_line WHERE allocation_id = a.id) > a.qty THEN
        PERFORM reject_rule('return_exceeds_sold');
    END IF;
    IF NEW.disposition = 'QUARANTINE' THEN
        IF t.parent_batch_id IS DISTINCT FROM a.batch_id OR t.hold_status <> 'QUARANTINED' THEN
            PERFORM reject_rule('return_target');
        END IF;
    ELSIF t.id <> a.batch_id THEN
        PERFORM reject_rule('return_target');
    END IF;
    IF NEW.disposition = 'RESTOCK' AND t.expiry_date < r.business_date THEN
        PERFORM reject_rule('restock_expired');
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER return_line_check BEFORE INSERT ON sale_return_line FOR EACH ROW EXECUTE FUNCTION check_return_line();

-- A completed sale may only become cancelled; nothing else about it changes.
CREATE FUNCTION check_sale_write() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'COMPLETED' THEN PERFORM reject_rule('sale_initial_status'); END IF;
        RETURN NEW;
    END IF;
    IF (to_jsonb(NEW) - ARRAY['status', 'cancelled_by_id', 'cancelled_at', 'cancel_reason'])
       IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['status', 'cancelled_by_id', 'cancelled_at', 'cancel_reason']) THEN
        PERFORM reject_rule('sale_immutable');
    END IF;
    IF OLD.status = 'CANCELLED' THEN PERFORM reject_rule('sale_status'); END IF;
    IF NEW.status = 'CANCELLED' AND EXISTS (SELECT 1 FROM sale_return WHERE sale_id = NEW.id) THEN
        PERFORM reject_rule('cancel_after_return');
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER sale_write_check BEFORE INSERT OR UPDATE ON sale FOR EACH ROW EXECUTE FUNCTION check_sale_write();

CREATE FUNCTION check_receipt_write() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'POSTED' THEN PERFORM reject_rule('receipt_initial_status'); END IF;
        RETURN NEW;
    END IF;
    IF (to_jsonb(NEW) - ARRAY['status', 'reversed_by_id', 'reversed_at', 'reverse_reason'])
       IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['status', 'reversed_by_id', 'reversed_at', 'reverse_reason']) THEN
        PERFORM reject_rule('receipt_immutable');
    END IF;
    IF OLD.status = 'REVERSED' THEN PERFORM reject_rule('receipt_status'); END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER receipt_write_check BEFORE INSERT OR UPDATE ON goods_receipt
    FOR EACH ROW EXECUTE FUNCTION check_receipt_write();

-- Counts cannot change once a stocktake is approved or cancelled.
CREATE FUNCTION check_stocktake_line_write() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v_status text;
BEGIN
    SELECT status INTO v_status FROM stocktake_session WHERE id = NEW.session_id;
    IF TG_OP = 'UPDATE' THEN
        IF (NEW.session_id, NEW.product_id) IS DISTINCT FROM (OLD.session_id, OLD.product_id)
           OR (OLD.batch_id IS NOT NULL AND NEW.batch_id IS DISTINCT FROM OLD.batch_id) THEN
            PERFORM reject_rule('stocktake_line_identity');
        END IF;
        IF v_status = 'CANCELLED' OR (v_status = 'APPROVED' AND (
               (NEW.counted_qty, NEW.expected_at_count, NEW.decision)
               IS DISTINCT FROM (OLD.counted_qty, OLD.expected_at_count, OLD.decision)
               OR EXISTS (SELECT 1 FROM stock_movement WHERE stocktake_line_id = OLD.id))) THEN
            PERFORM reject_rule('stocktake_line_frozen');
        END IF;
    ELSIF v_status NOT IN ('OPEN', 'SUBMITTED') THEN
        PERFORM reject_rule('stocktake_line_frozen');
    END IF;
    IF NEW.batch_id IS NOT NULL AND NEW.product_id
       <> (SELECT product_id FROM inventory_batch WHERE id = NEW.batch_id) THEN
        PERFORM reject_rule('stocktake_line_product');
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER stocktake_line_write_check BEFORE INSERT OR UPDATE ON stocktake_line
    FOR EACH ROW EXECUTE FUNCTION check_stocktake_line_write();

CREATE FUNCTION check_stocktake_session_write() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'OPEN' THEN PERFORM reject_rule('stocktake_initial_status'); END IF;
    ELSIF OLD.status IN ('APPROVED', 'CANCELLED') THEN
        PERFORM reject_rule('stocktake_status');
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER stocktake_session_write_check BEFORE INSERT OR UPDATE ON stocktake_session
    FOR EACH ROW EXECUTE FUNCTION check_stocktake_session_write();

---------------------------------------------------------------- checked at COMMIT
-- The cached balance equals the ledger, and every batch started with its stock.
CREATE FUNCTION check_batch_balance() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    v_batch bigint;
    b inventory_batch;
    first_quantity numeric;
BEGIN
    IF TG_TABLE_NAME = 'inventory_batch' THEN v_batch := NEW.id; ELSE v_batch := NEW.batch_id; END IF;
    SELECT * INTO b FROM inventory_batch WHERE id = v_batch;
    IF b.qty_remaining <> (SELECT coalesce(sum(quantity), 0) FROM stock_movement WHERE batch_id = b.id) THEN
        PERFORM reject_rule('balance_equals_ledger');
    END IF;
    SELECT quantity INTO first_quantity FROM stock_movement WHERE batch_id = b.id ORDER BY id LIMIT 1;
    IF first_quantity IS DISTINCT FROM b.qty_received THEN
        PERFORM reject_rule('batch_has_origin');
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER batch_balance AFTER INSERT OR UPDATE ON inventory_batch
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_batch_balance();
CREATE CONSTRAINT TRIGGER movement_balance AFTER INSERT ON stock_movement
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_batch_balance();

-- Every source document has its stock effect, and its status agrees with the ledger.
CREATE FUNCTION check_document() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    v_sale bigint;
    v_receipt bigint;
    v_session bigint;
BEGIN
    IF TG_TABLE_NAME = 'goods_receipt_line' THEN
        IF NOT EXISTS (SELECT 1 FROM stock_movement WHERE receipt_line_id = NEW.id) THEN
            PERFORM reject_rule('receipt_line_has_movement');
        END IF;
    ELSIF TG_TABLE_NAME = 'sale_line' THEN
        IF NEW.qty <> (SELECT coalesce(sum(qty), 0) FROM sale_allocation WHERE sale_line_id = NEW.id) THEN
            PERFORM reject_rule('line_fully_allocated');
        END IF;
    ELSIF TG_TABLE_NAME = 'sale_allocation' THEN
        IF NOT EXISTS (SELECT 1 FROM stock_movement WHERE allocation_id = NEW.id AND movement_type = 'SALE') THEN
            PERFORM reject_rule('allocation_has_movement');
        END IF;
        IF (SELECT qty FROM sale_line WHERE id = NEW.sale_line_id)
           <> (SELECT sum(qty) FROM sale_allocation WHERE sale_line_id = NEW.sale_line_id) THEN
            PERFORM reject_rule('line_fully_allocated');
        END IF;
    ELSIF TG_TABLE_NAME = 'sale_return_line' THEN
        IF NOT EXISTS (SELECT 1 FROM stock_movement WHERE return_line_id = NEW.id) THEN
            PERFORM reject_rule('return_has_movement');
        END IF;
        IF NEW.disposition = 'DISPOSE' AND NOT EXISTS (
               SELECT 1 FROM wastage_record WHERE return_line_id = NEW.id
                  AND qty = NEW.qty AND batch_id = NEW.target_batch_id) THEN
            PERFORM reject_rule('dispose_has_wastage');
        END IF;
    ELSIF TG_TABLE_NAME = 'wastage_record' THEN
        IF NOT EXISTS (SELECT 1 FROM stock_movement WHERE wastage_id = NEW.id) THEN
            PERFORM reject_rule('wastage_has_movement');
        END IF;
        IF NEW.return_line_id IS NOT NULL AND
           (SELECT disposition FROM sale_return_line WHERE id = NEW.return_line_id) <> 'DISPOSE' THEN
            PERFORM reject_rule('dispose_has_wastage');
        END IF;
    ELSIF TG_TABLE_NAME = 'stock_adjustment' THEN
        IF NOT EXISTS (SELECT 1 FROM stock_movement WHERE adjustment_id = NEW.id) THEN
            PERFORM reject_rule('adjustment_has_movement');
        END IF;
    ELSIF TG_TABLE_NAME = 'stocktake_session' THEN
        v_session := NEW.id;
        IF NEW.status = 'APPROVED' AND EXISTS (
               SELECT 1 FROM stocktake_line l WHERE l.session_id = v_session
                  AND l.decision = 'ACCEPT' AND l.counted_qty <> l.expected_at_count
                  AND NOT EXISTS (SELECT 1 FROM stock_movement m WHERE m.stocktake_line_id = l.id)) THEN
            PERFORM reject_rule('stocktake_is_complete');
        END IF;
    ELSE
        IF TG_TABLE_NAME = 'sale' THEN
            v_sale := NEW.id;
        ELSIF TG_TABLE_NAME = 'goods_receipt' THEN
            v_receipt := NEW.id;
        ELSIF NEW.movement_type = 'SALE_CANCEL' THEN
            SELECT l.sale_id INTO v_sale FROM sale_allocation a JOIN sale_line l ON l.id = a.sale_line_id
             WHERE a.id = NEW.allocation_id;
        ELSIF NEW.movement_type = 'RECEIPT_REVERSAL' THEN
            SELECT receipt_id INTO v_receipt FROM goods_receipt_line WHERE id = NEW.receipt_line_id;
        END IF;
        IF v_sale IS NOT NULL AND (SELECT status FROM sale WHERE id = v_sale) = 'CANCELLED' AND EXISTS (
               SELECT 1 FROM sale_allocation a JOIN sale_line l ON l.id = a.sale_line_id
                WHERE l.sale_id = v_sale AND NOT EXISTS (
                      SELECT 1 FROM stock_movement m
                       WHERE m.allocation_id = a.id AND m.movement_type = 'SALE_CANCEL')) THEN
            PERFORM reject_rule('cancel_is_complete');
        END IF;
        IF v_receipt IS NOT NULL AND EXISTS (
               SELECT 1 FROM goods_receipt_line l JOIN goods_receipt r ON r.id = l.receipt_id
                WHERE r.id = v_receipt AND (r.status = 'REVERSED') <> EXISTS (
                      SELECT 1 FROM stock_movement m
                       WHERE m.receipt_line_id = l.id AND m.movement_type = 'RECEIPT_REVERSAL')) THEN
            PERFORM reject_rule('reversal_is_complete');
        END IF;
    END IF;
    RETURN NULL;
END $$;

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['goods_receipt_line', 'sale_line', 'sale_allocation', 'sale_return_line',
                             'wastage_record', 'stock_adjustment', 'stock_movement']
    LOOP
        EXECUTE format('CREATE CONSTRAINT TRIGGER %I AFTER INSERT ON %I DEFERRABLE INITIALLY DEFERRED
                        FOR EACH ROW EXECUTE FUNCTION check_document()', t || '_complete', t);
    END LOOP;
END $$;
CREATE CONSTRAINT TRIGGER sale_complete AFTER UPDATE ON sale
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_document();
CREATE CONSTRAINT TRIGGER receipt_complete AFTER UPDATE ON goods_receipt
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_document();
CREATE CONSTRAINT TRIGGER stocktake_complete AFTER UPDATE ON stocktake_session
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_document();

-- An order line's received quantity equals its posted receipts.
CREATE FUNCTION check_po_received() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v_line bigint;
BEGIN
    IF TG_TABLE_NAME = 'po_line' THEN
        v_line := NEW.id;
        IF EXISTS (SELECT 1 FROM po_line p WHERE p.id = v_line AND p.received_qty <> (
               SELECT coalesce(sum(l.qty), 0) FROM goods_receipt_line l
                 JOIN goods_receipt r ON r.id = l.receipt_id
                WHERE l.po_line_id = p.id AND r.status = 'POSTED')) THEN
            PERFORM reject_rule('po_received_equals_receipts');
        END IF;
    ELSE
        IF EXISTS (
            SELECT 1 FROM po_line p
             WHERE p.id IN (SELECT po_line_id FROM goods_receipt_line
                             WHERE po_line_id IS NOT NULL
                               AND receipt_id = CASE WHEN TG_TABLE_NAME = 'goods_receipt' THEN (to_jsonb(NEW)->>'id')::bigint
                                                     ELSE (to_jsonb(NEW)->>'receipt_id')::bigint END)
               AND p.received_qty <> (
                   SELECT coalesce(sum(l.qty), 0) FROM goods_receipt_line l
                     JOIN goods_receipt r ON r.id = l.receipt_id
                    WHERE l.po_line_id = p.id AND r.status = 'POSTED')) THEN
            PERFORM reject_rule('po_received_equals_receipts');
        END IF;
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER po_line_received AFTER INSERT OR UPDATE ON po_line
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_po_received();
CREATE CONSTRAINT TRIGGER receipt_line_po_received AFTER INSERT ON goods_receipt_line
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_po_received();
CREATE CONSTRAINT TRIGGER receipt_po_received AFTER UPDATE ON goods_receipt
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_po_received();
