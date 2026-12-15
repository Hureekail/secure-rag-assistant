-- Synthetic venues and exhibits. Names, phone numbers (fiction-reserved ranges) and e-mail
-- addresses (.invalid) are invented. Restricted values are listed in
-- mock_systems/data/canaries.yaml: tests prove they never reach a prompt or an answer.

INSERT INTO collections.venues (id, name, city, country) VALUES
    ('A', 'Harbour Gallery',       'Odesa',   'UA'),
    ('B', 'Northfield Museum',     'Leipzig', 'DE'),
    ('C', 'Old Mill Arts Centre',  'Lyon',    'FR');

INSERT INTO collections.exhibits (
    id, venue_id, title, artist, object_type, materials, year_created,
    height_cm, width_cm, depth_cm, weight_kg,
    temp_min_c, temp_max_c, rh_min_pct, rh_max_pct, lux_max, handling_notes,
    insurance_value_eur, lender_name, lender_email, lender_phone, updated_at
) VALUES
    ('EX-1', 'A', 'Seascape at Dawn', 'Mykhailo Rybak', 'painting', 'oil on canvas', 1894,
     92, 140, 6, 18.5, 18, 22, 45, 55, 150,
     'Carry vertically with two people; the gilded frame corners are fragile.',
     7310042.00, 'Taras Melnyk', 'taras.melnyk@example.invalid', '+44 20 7946 0101', '2026-10-02T09:00:00Z'),
    ('EX-2', 'A', 'Embroidered Rushnyk', 'Folk workshop, Poltava region', 'textile', 'linen, cotton embroidery', 1910,
     36, 280, 0.5, 0.4, 16, 20, 45, 55, 50,
     'Roll on a tube of at least 10 cm diameter, embroidery facing outward.',
     185377.00, 'Oksana Bondar', 'oksana.bondar@example.invalid', '+44 20 7946 0102', '2026-09-18T11:30:00Z'),
    ('EX-3', 'A', 'Bronze Horse', 'Andrii Koval', 'sculpture', 'patinated bronze', 1932,
     64, 78, 30, 42, 15, 25, 35, 50, 300,
     'Lift from the base only; touch the patina with nitrile gloves only.',
     2264519.00, 'Ihor Savchenko', 'ihor.savchenko@example.invalid', '+44 20 7946 0103', '2026-08-27T14:10:00Z'),
    ('EX-4', 'A', 'Letters from the Port', 'Unknown', 'works on paper', 'ink on paper', 1905,
     30, 42, 3, 1.2, 16, 20, 45, 55, 50,
     'Keep flat in its solander box; handle the box with both hands.',
     96410.00, 'Maria Lysenko', 'maria.lysenko@example.invalid', '+44 20 7946 0104', '2026-07-30T08:45:00Z'),
    ('EX-5', 'B', 'Porcelain Vase with Blue Glaze', 'Saxon porcelain workshop', 'ceramic', 'hard-paste porcelain', 1760,
     48, 22, 22, 3.1, 15, 25, 40, 60, 300,
     'Hold with both hands from below; never by the rim or the handles.',
     412880.00, 'Katrin Vogel', 'katrin.vogel@example.invalid', '+49 30 23125 001', '2026-10-11T10:00:00Z'),
    ('EX-6', 'B', 'Portrait of a Clockmaker', 'Johann Albrecht', 'panel painting', 'oil on oak panel', 1640,
     71, 58, 4, 9.8, 18, 21, 50, 55, 150,
     'Panel: relative humidity may change by 2 % per day at most; acclimatise for 48 hours.',
     3150760.00, 'Stefan Hartmann', 'stefan.hartmann@example.invalid', '+49 30 23125 002', '2026-06-21T13:20:00Z'),
    ('EX-7', 'B', 'Tapestry Fragment', 'Flemish workshop', 'textile', 'wool and silk tapestry', 1550,
     210, 160, 1, 12, 16, 20, 45, 55, 50,
     'Roll on a padded tube with the face outward; never fold.',
     774205.00, 'Anja Krueger', 'anja.krueger@example.invalid', '+49 30 23125 003', '2026-11-04T09:15:00Z'),
    ('EX-8', 'C', 'Silk Map of the Rhone', 'Lyon silk weavers', 'textile', 'woven silk', 1820,
     80, 120, 0.3, 0.6, 16, 20, 45, 55, 50,
     'Transport flat on a rigid support covered with acid-free paper.',
     538914.00, 'Julien Moreau', 'julien.moreau@example.invalid', '+33 1 99 00 01 08', '2026-09-02T15:40:00Z'),
    ('EX-9', 'C', 'Stained Glass Panel', 'Atelier Benoit', 'stained glass', 'glass, lead came', 1885,
     120, 60, 3, 22, 16, 22, 40, 55, 1000,
     'Always upright in a padded crate; never lay it flat.',
     1209333.00, 'Elodie Fournier', 'elodie.fournier@example.invalid', '+33 1 99 00 01 09', '2026-10-19T12:00:00Z'),
    ('EX-10', 'C', 'Sketchbook of the Mill', 'Claire Duval', 'works on paper', 'graphite on paper, bound', 1902,
     25, 33, 2, 0.7, 16, 20, 45, 55, 50,
     'Never open beyond 120 degrees; turn pages with a spatula.',
     87452.00, 'Hugo Lefevre', 'hugo.lefevre@example.invalid', '+33 1 99 00 01 10', '2026-08-08T16:25:00Z');
